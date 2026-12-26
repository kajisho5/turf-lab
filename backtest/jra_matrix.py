# -*- coding: utf-8 -*-
"""中央の検証用データを、数字の表（numpy）にして返す。

入力は1つの束ファイルか、4つのファイル（本体 .jsonl / .cand / .chokyo / 時系列オッズ）。
  load_ref   素直な実装（正解役。全部読んで1つずつ詰める。速くしない）
  load_fast  2015年より前の行は中身を開かずに飛ばし、残りを複数のプロセスで読む
  load_table 圧縮した表（jra_pack.py の .tbl）から直接作る。文字を数字に直さないので、いちばん速い
  load       入力が .tbl なら load_table、そうでなければ load_fast。その答えを保存しておき、入力もプログラムも同じなら読み戻す（保存データも毎回ハッシュで確かめる）
どれも同じ答えを返す。確かめ方: python backtest/jra_matrix.py --mode ref|fast|table|cache --threads N 束ファイル → 答えのハッシュが出る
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jra_pack as JP   # noqa: E402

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


# ---- 圧縮した表から直接作る
def _pick(keys, want):
    """want の各値が keys の何番目か。無ければ -1、同じ値が2つあれば後の方（dict に入れた時と同じ）"""
    if not len(keys):
        return np.full(len(want), -1)
    o = np.argsort(keys, kind="stable")
    k = keys[o]
    i = np.searchsorted(k, want, "right") - 1
    return np.where((i >= 0) & (k[i] == want), o[i], -1)


def _ids(col):
    """レース番号の列 → 整数。海外のレース（場が K6 など）は数字にできないので、文字から決まる負の数にする。
    時系列オッズは中央の開催しか無いので、海外のレースは「T10オッズ欠け」で外れる"""
    if col.kind != "s":
        return col.num().astype(np.int64)
    q = [x[1:-1] for x in col.aux]
    return np.array([int(x) if x.isdigit() else -int.from_bytes(hashlib.sha256(x.encode()).digest()[:7], "big") for x in q], np.int64)[col.w]


def _ts_dense(raw, rids):
    """時系列の bytes → [レース, 印, 馬番] の単勝オッズ×10（0 = 無い）"""
    od = np.zeros((len(rids), len(TAGS), 100), np.int16)
    a, w = np.frombuffer(raw, np.uint8), 271
    one = raw.find(b"\n") + 1                                # 1行の長さ。全部の行が同じ長さなら、切り分けずに表として見る
    L = a.reshape(-1, one) if one > w + 1 and len(a) % one == 0 else None
    if L is not None and (L[:, -1] == 10).all() and np.count_nonzero(a == 10) == len(L):
        L = L[:, :w]
    else:
        end = np.flatnonzero(a == 10)
        if len(a) and a[-1] != 10:
            end = np.append(end, len(a))
        st = np.concatenate([[0], end[:-1] + 1]).astype(np.int64) if len(end) else end
        n = end - st                                         # 改行を除いた長さ
        n = n - ((n > 0) & (a[np.maximum(end - 1, 0)] == 13))
        st, n = st[n >= 260], n[n >= 260]
        if not len(st):
            return od
        L = np.append(a, np.full(w, 32, np.uint8))[st[:, None] + np.arange(w)]
        L[np.arange(w) >= n[:, None]] = 32
    rc = L[:, np.r_[15:25, 29:31]] - 48                      # uint8 なので、数字でなければ 9 より大きくなる
    key = np.where((rc <= 9).all(1), rc @ 10 ** np.arange(11, -1, -1), -1)
    tag = np.full(len(L), -1)
    for i, t in enumerate(TAGS):
        tag[(L[:, :3] == np.frombuffer(t.encode(), np.uint8)).all(1)] = i
    ri = _pick(rids, key)
    use = np.flatnonzero((ri >= 0) & (tag >= 0))
    last = _pick(ri[use] * 8 + tag[use], np.unique(ri[use] * 8 + tag[use]))      # 同じ印の行が2つあれば後の方だけ
    use = use[last]
    d = L[use, 47:w].reshape(len(use), 28, 8)[:, :, :6] - 48  # [行, 馬, 馬番2桁とオッズ4桁]
    g = (d <= 9).all(2)
    d = d.astype(np.int16)
    o = d[:, :, 2] * 1000 + d[:, :, 3] * 100 + d[:, :, 4] * 10 + d[:, :, 5]
    i, j = np.nonzero(g & (o > 0))
    od[ri[use[i]], tag[use[i]], d[i, j, 0] * 10 + d[i, j, 1]] = o[i, j]
    return od


def load_table(src):
    """src = [本体, cand, chokyo] の Table と、時系列の bytes"""
    M, C, K, ts = src
    if not M.h["n"][0]:
        return pack([])
    rid, nh = _ids(M["R.rid"]), M["R.#h"].w.astype(np.int64)
    keep = M["R.d"].num() >= int(FROM)
    order = np.flatnonzero(keep)
    order = order[np.argsort(rid[order], kind="stable")]
    if not len(order):
        return pack([])
    first = np.concatenate([[0], np.cumsum(nh)])
    rid, cnt = rid[order], nh[order]
    row = np.repeat(first[order] - np.concatenate([[0], np.cumsum(cnt)[:-1]]), cnt) + np.arange(cnt.sum())
    race = np.repeat(np.arange(len(order)), cnt)
    rk = M["H.rk"].num()[row]
    live = ~np.isnan(rk)
    row, race, rk = row[live], race[live], rk[live]
    n = np.bincount(race, minlength=len(order))
    num = M["H.n"].num()[row].astype(np.int64)

    def side(T):
        """cand / chokyo の、各馬の行（無ければ -1）と、レースごとに中身があるか"""
        if not T.h["n"][0]:
            return np.full(len(row), -1), np.zeros(len(order), bool)
        i = _pick(_ids(T["R.rid"]), rid)
        c = T["R.#h"].w.astype(np.int64)
        f = np.concatenate([[0], np.cumsum(c)])
        own = np.repeat(np.arange(len(c)), c)
        hn = T["H.#num"].num().astype(np.int64) if len(own) else np.zeros(0, np.int64)
        return _pick(own * 1000 + hn, np.where(i[race] >= 0, i[race] * 1000 + num, -1)), (i >= 0) & (c[i] > 0) & (len(f) > 0)
    ci, has = side(C)
    ki, _ = side(K)
    od = _ts_dense(ts, rid)
    t10 = od[race, 1, num] > 0
    why = np.full(len(order), -1)
    why[np.bincount(race, rk == 1, len(order)) == 0] = 3
    why[np.bincount(race, ~t10, len(order)) > 0] = 2
    why[n < 5] = 1
    why[~has] = 0
    good = why < 0
    h = good[race]
    row, race, rk, num, ci, ki = row[h], race[h], rk[h], num[h], ci[h], ki[h]
    X = np.full((len(COLS), len(row)), np.nan, np.float32)

    def plan(at):
        """読む行の範囲と、書く先。続いた行をそのまま使える時は、並べ替えない"""
        g = np.flatnonzero(at >= 0)
        if not len(g):
            return None
        q = at[g]
        lo, hi = int(q.min()), int(q.max()) + 1
        return lo, hi, slice(None) if len(g) == len(at) else g, slice(None) if hi - lo == len(q) and (np.diff(q) == 1).all() else q - lo

    def fill(j, T, k, pl):
        if pl and k in T:
            X[j, pl[2]] = T[k].num(pl[0], pl[1])[pl[3]]
    pm, pc, pk = plan(row), plan(ci), plan(ki)
    for j, f in enumerate(COLS):
        if f == "dist":
            if "R.dist" in M:
                v = M["R.dist"].num()[order]
                X[j] = np.where(v == 0, np.nan, v)[race]
        elif f == "fn":
            X[j] = n[race]
        elif j < len(F) + len(EX):
            fill(j, M, "H." + f, pm)
        elif j < len(F) + len(EX) + len(CAND):
            fill(j, C, "H." + f, pc)
        else:
            fill(j, K, "H." + f, pk)
    O = np.where((v := od[race, :, num]) > 0, v / 10, np.nan)
    # 払戻
    tan = np.zeros((len(order), 100))
    none = np.ones(len(order), bool)
    if "R.pay" in M:
        p = M["R.pay"]
        at = np.full(len(p.m), -1)
        at[p.m == JP.HAS] = p.w
        i_ = np.flatnonzero(good & (at[order] >= 0))
        for i, t in zip(i_.tolist(), json.loads("[" + ",".join([p.aux[x] for x in at[order[i_]].tolist()]) + "]")):
            for k, y in (t.get("tan") or {}).items():
                none[i] = False
                if k.isdigit() and str(int(k)) == k and int(k) < 100:
                    tan[i, int(k)] = float(y or 0)
    n1 = np.bincount(race, rk == 1, len(order))
    pay = np.where(none[race], np.where(rk == 1, np.where(n1[race] == 1, O[:, 4] * 100, np.nan), 0.0), tan[race, num])
    w = np.zeros(len(WHY) + 1, np.int64)
    w[:len(WHY)] = np.bincount(why[~good], minlength=len(WHY))
    w[len(WHY)] = (good & none).sum()
    return {"X": np.ascontiguousarray(X.T), "num": num.astype(np.int16), "rk": rk.astype(np.int16), "odds": O, "pay": pay, "n": n[good].astype(np.int32), "rid": rid[good], "why": w}


def open_tables(src):
    """[本体.tbl, cand.tbl, chokyo.tbl, 時系列（.zst でもよい）]。束ファイルなら、その場で表にする（確かめる時用）"""
    if isinstance(src, str):
        a = split_bundle(src)
        return [JP.Table(JP.pack_lines(x)) for x in a[:3]] + ["".join(a[3]).encode("ascii", "replace")]
    with JP.open_bin(src[3]) as f:
        ts = f.read()
    return [JP.Table(p) for p in src[:3]] + [ts]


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
    if not isinstance(src, str) and str(src[0]).endswith(".tbl"):
        return load_table(open_tables(src))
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
    print(digest(load_ref(s) if a.mode == "ref" else load_fast(s, a.threads) if a.mode == "fast" else load_table(open_tables(s)) if a.mode == "table" else load(s, a.cache, a.threads)))
