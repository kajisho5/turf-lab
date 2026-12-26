# -*- coding: utf-8 -*-
"""中央の検証用データを、数字の表（numpy）にして返す。

入力は1つの束ファイルか、4つのファイル（本体 .jsonl / .cand / .chokyo / 時系列オッズ）。
  load_ref   素直な実装（正解役。全部読んで1つずつ詰める。速くしない）
  load_fast  2015年より前の行は中身を開かずに飛ばし、残りを複数のプロセスで読む
  load       load_fast の答えを保存しておき、入力もプログラムも同じなら読み戻す（保存データも毎回ハッシュで確かめる）
3つは同じ答えを返す。確かめ方: python backtest/jra_matrix.py --mode ref|fast|cache --threads N 束ファイル → 答えのハッシュが出る
"""
import concurrent.futures as cf
import hashlib
import io
import json
import math
import os
import sys
import zipfile

import numpy as np

FROM = "20150115"
SURF = {"芝": 0.0, "ダート": 1.0, "ダ": 1.0, "障害": 2.0}
F = ["wk", "age", "ar", "fpf", "lpf", "bpf", "np", "wr", "dr", "owr", "o2r", "dist", "fn", "rest", "dchg", "tchg", "prk", "ppop",
     "pmiss", "trend", "vrank", "cn", "ct3", "swin", "jkchg", "pgap", "restdev", "clvchg", "sqr", "jkr", "trr"]   # ltr_model_jra.txt と同じ並び
EX = ["wt", "wd"]
CAND = ["sf1", "sfb", "sfa", "af1", "afb", "afa", "btf", "kin", "kchg", "blk", "blk1", "dmr", "dmt"]
CHK = ["hz", "hlast", "hl", "wz", "wlast", "wl", "cz", "cnt", "gap"]
COLS = F + EX + CAND + CHK
TAGS = ("T30", "T10", "T05", "T02", "FIN")
WHY = ("材料なし(障害など)", "5頭未満", "T10オッズ欠け", "勝ち馬なし")


def ts_odds(line):
    """'T10 O11…' の行 → (rid, 印, {馬番: 単勝オッズ})。買えない馬（---- や 0000）は入れない"""
    r = line[4:]
    d = {}
    for i in range(43, 267, 8):
        n, o = r[i:i + 2], r[i + 2:i + 6]
        if n.isdigit() and o.isdigit() and int(o) > 0:
            d[int(n)] = int(o) / 10
    return r[11:21] + r[25:27], line[:3], d


def one_race(rc, cand, chk, ts):
    """1レース → (行の表, 馬番, 着順, オッズ5時点, 払戻) か、使わない理由の番号"""
    if not cand:
        return 0
    hs = [h for h in rc["h"] if h.get("rk") is not None]
    if len(hs) < 5:
        return 1
    ns = [int(h["n"]) for h in hs]
    t10 = ts.get("T10") or {}
    if any(n not in t10 for n in ns):
        return 2
    if not any(h["rk"] == 1 for h in hs):
        return 3
    tan = (rc.get("pay") or {}).get("tan") or {}
    fin = ts.get("FIN") or {}
    n1 = sum(h["rk"] == 1 for h in hs)
    X, O, P = [], [], []
    for h, n in zip(hs, ns):
        s = str(n)
        c, k = cand.get(s) or {}, chk.get(s) or {}
        v = [rc.get("dist") or None if f == "dist" else len(hs) if f == "fn" else h.get(f) for f in F]
        v += [h.get(f) for f in EX] + [c.get(f) for f in CAND] + [k.get(f) for f in CHK]
        X.append([math.nan if x is None else float(x) for x in v])
        O.append([(ts.get(t) or {}).get(n, math.nan) for t in TAGS])
        if tan:
            P.append(float(tan.get(s, 0) or 0))
        else:                                   # 払戻の記録が欠けているレースは、確定オッズから出す（同着なら使わない）
            P.append((fin.get(n, math.nan) * 100 if n1 == 1 else math.nan) if h["rk"] == 1 else 0.0)
    return X, ns, [h["rk"] for h in hs], O, P, not tan


def pack(rows):
    """[(rid, one_race の答え)] → 表。rid の順に並べる"""
    rows = sorted(rows, key=lambda t: t[0])
    why = np.zeros(len(WHY) + 1, np.int64)
    X, num, rk, od, pay, n, rid = [], [], [], [], [], [], []
    for r, a in rows:
        if isinstance(a, int):
            why[a] += 1
            continue
        x, ns, k, o, p, filled = a
        why[len(WHY)] += filled
        X += x
        num += ns
        rk += k
        od += o
        pay += p
        n.append(len(ns))
        rid.append(int(r))
    return {"X": np.array(X, np.float32).reshape(-1, len(COLS)), "num": np.array(num, np.int16), "rk": np.array(rk, np.int16),
            "odds": np.array(od, np.float64).reshape(-1, len(TAGS)), "pay": np.array(pay, np.float64),
            "n": np.array(n, np.int32), "rid": np.array(rid, np.int64), "why": why}


# ---- 入力。どちらの場合も [本体, cand, chokyo, 時系列] の4つのバイト列の並びにする
def split_bundle(path):
    """束ファイル: 行の頭の1文字（M/C/K/T）で中身を分ける"""
    out = {"M": [], "C": [], "K": [], "T": []}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line[:1] in out:
                out[line[0]].append(line[1:])
    return [out[k] for k in "MCKT"]


def open_parts(src):
    if isinstance(src, str):
        return split_bundle(src)
    return [open(p, encoding="utf-8" if i < 3 else "ascii", errors="strict" if i < 3 else "replace") for i, p in enumerate(src)]


def load_ref(src):
    main, cand, chk, ts = open_parts(src)
    C = dict(json.loads(x) for x in cand if x.strip())
    K = dict(json.loads(x) for x in chk if x.strip())
    T = {}
    for line in ts:
        if len(line) > 260:
            rid, tag, d = ts_odds(line)
            T.setdefault(rid, {})[tag] = d
    rows = []
    for line in main:
        if not line.strip():
            continue
        rc = json.loads(line)
        if rc["d"] < FROM:
            continue
        rows.append((rc["rid"], one_race(rc, C.get(rc["rid"]), K.get(rc["rid"]) or {}, T.get(rc["rid"]) or {})))
    return pack(rows)


def _work(job):
    main, C, K, T = job
    out = []
    for rid, line in main:
        ts = {}
        for t in T.get(rid, ()):
            _, tag, d = ts_odds(t)
            ts[tag] = d
        c, k = C.get(rid), K.get(rid)
        out.append((rid, one_race(json.loads(line), json.loads(c)[1] if c else None, json.loads(k)[1] if k else {}, ts)))
    return out


def load_fast(src, threads=None):
    """中身を開くのは要る行だけ。本体は {"rid": "2015… 、cand と chokyo は ["2015… で始まるので、頭だけ見て決める"""
    threads = threads or os.cpu_count() or 1
    main, cand, chk, ts = open_parts(src)
    y = FROM[:8]
    M = [(x[9:21], x) for x in main if x[:9] == '{"rid": "' and x[9:17] >= y]
    C = {x[2:14]: x for x in cand if x[2:10] >= y}
    K = {x[2:14]: x for x in chk if x[2:10] >= y}
    T = {}
    for x in ts:
        if len(x) > 260:
            T.setdefault(x[15:25] + x[29:31], []).append(x)
    size = max(1, len(M) // (threads * 4) + 1)
    jobs = []
    for i in range(0, len(M), size):
        m = M[i:i + size]
        ids = [r for r, _ in m]
        jobs.append((m, {r: C[r] for r in ids if r in C}, {r: K[r] for r in ids if r in K}, {r: T[r] for r in ids if r in T}))
    if threads == 1 or len(jobs) < 2:
        parts = map(_work, jobs)
    else:
        with cf.ProcessPoolExecutor(threads) as ex:
            parts = list(ex.map(_work, jobs))
    return pack([r for p in parts for r in p])


# ---- 保存しておく
def key_of(src):
    h = hashlib.sha256()
    for part in (b"jra_matrix/1", np.__version__.encode(), sys.version.encode()):
        h.update(len(part).to_bytes(8, "little") + part)
    for p in [os.path.abspath(__file__)] + ([src] if isinstance(src, str) else list(src)):
        d = hashlib.sha256()
        with open(p, "rb") as f:
            while b := f.read(1 << 20):
                d.update(b)
        h.update(d.digest())
    return h.hexdigest()


def load(src, cache=None, threads=None):
    if not cache:
        return load_fast(src, threads)
    path = os.path.join(cache, key_of(src) + ".npz")
    try:
        with open(path, "rb") as f:
            raw = f.read()
        if hashlib.sha256(raw[32:]).digest() == raw[:32]:
            z = np.load(io.BytesIO(raw[32:]), allow_pickle=False)
            return {k: z[k] for k in z.files}
    except (OSError, ValueError, zipfile.BadZipFile):
        pass
    D = load_fast(src, threads)
    try:
        b = io.BytesIO()
        np.savez(b, **D)
        raw = b.getvalue()
        os.makedirs(cache, exist_ok=True)
        with open(path + f".{os.getpid()}", "wb") as f:
            f.write(hashlib.sha256(raw).digest() + raw)
        os.replace(path + f".{os.getpid()}", path)
    except OSError:
        pass
    return D


def digest(D):
    h = hashlib.sha256()
    for k in sorted(D):
        a = D[k]
        h.update(f"{k} {a.dtype} {a.shape} ".encode() + a.tobytes())
    return f"{h.hexdigest()} races={len(D['n'])} rows={len(D['X'])} why={D['why'].tolist()}"


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="ref")
    ap.add_argument("--threads", type=int, default=None)
    ap.add_argument("--cache")
    ap.add_argument("src", nargs="+")
    a = ap.parse_args()
    s = a.src[0] if len(a.src) == 1 else a.src
    print(digest(load_ref(s) if a.mode == "ref" else load_fast(s, a.threads) if a.mode == "fast" else load(s, a.cache, a.threads)))
