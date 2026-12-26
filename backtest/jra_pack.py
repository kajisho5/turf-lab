# -*- coding: utf-8 -*-
"""中央データの圧縮と、圧縮したままの読み取り。元に戻すと1バイトも違わない。

2種類ある:
  .zst  どんなファイルでも。JRA-VAN の元データ（.txt）用。open_bin() なら、元が無くて .zst だけある時も同じように読める
  .tbl  検証用データ（bt_jra.jsonl と .cand / .chokyo）用。項目ごとの列に分け、数字の型を詰めてから圧縮する。
        文字を数字に直す手間が無く、要る列だけ読める（使う側は jra_matrix.py）
使い方:
  python backtest/jra_pack.py zst   ファイル...   → ファイル.zst を作る
  python backtest/jra_pack.py tbl   ファイル...   → ファイル.tbl を作る
  python backtest/jra_pack.py check ファイル...   → 圧縮した方（.zst / .tbl）が、元のファイルと同じかを見る
  python backtest/jra_pack.py back  ファイル...   → 圧縮した方から元のファイルを作る（すでにあれば何もしない）
作る時も、戻して元と同じと確かめてから名前を付ける。元のファイルは消さない。
要るもの: pip install zstandard（Python 3.14 以降は不要）
"""
import collections
import hashlib
import io
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from jra_zst import BLOCK, Whole, _lib, open_bin, pack_zst, sha as _sha   # noqa: E402

_comp, _decomp = _lib()[:2]
MAGIC = b"JRATBL1\n"
NA, NONE, HAS, NEG = 0, 1, 2, 3          # 項目が無い / null / 値がある / 値は -0.0



# ---- .tbl の列
def _small(a):
    for d in (np.int8, np.int16, np.int32):
        if not len(a) or (a.min() >= np.iinfo(d).min and a.max() <= np.iinfo(d).max):
            return a.astype(d)
    return a.astype(np.int64)


def _enc(v):
    m = np.fromiter((NA if x is _na else NONE if x is None else NEG if type(x) is float and x == 0 and math.copysign(1, x) < 0 else HAS for x in v), np.uint8, len(v))
    w = [x for x, k in zip(v, m.tolist()) if k == HAS]
    ty = {type(x) for x in w}
    aux, body = None, None
    if ty <= {int} and all(-2**62 < x < 2**62 for x in w):
        kind, body = "i", _small(np.array(w, np.int64))
    elif ty == {float}:
        f = np.array(w, np.float64)
        if np.isfinite(f).all() and np.abs(f).max() < 2**40:
            for k in range(7):                              # 小数点以下が k 桁までなら、10^k 倍した整数で持つ
                i = np.rint(f * 10**k)
                if np.array_equal(i / 10**k, f):
                    kind, aux, body = "d", k, _small(i.astype(np.int64))
                    break
    elif ty == {str} and all(x.isascii() and x.isdigit() and len(x) < 18 for x in w):
        a = {len(x) for x in w}
        if all(x[0] != "0" or x == "0" for x in w):
            kind, aux, body = "q", 0, _small(np.array([int(x) for x in w], np.int64))
        elif len(a) == 1:
            kind, aux, body = "q", a.pop(), _small(np.array([int(x) for x in w], np.int64))
    if body is None:                                        # そのほかは、出てくる値の一覧と番号
        s = [json.dumps(x, ensure_ascii=False) for x in w]
        aux = sorted(set(s))
        ix = {x: i for i, x in enumerate(aux)}
        kind, body = "s", _small(np.array([ix[x] for x in s], np.int64))
    one = len(set(m.tolist())) < 2
    head = json.dumps([kind, body.dtype.str, aux, len(v), len(w), int(m[0]) if one and len(m) else HAS, 0 if one else len(m)], ensure_ascii=False).encode()
    return _comp(len(head).to_bytes(4, "little") + head + (b"" if one else m.tobytes()) + body.tobytes())


class Col:
    """1列。m = 項目が無い/null/ある、w = ある所だけの値"""
    def __init__(self, raw):
        b = _decomp(raw)
        n = int.from_bytes(b[:4], "little")
        self.kind, dt, self.aux, N, nw, m0, lp = json.loads(b[4:4 + n])
        self.m = np.frombuffer(b, np.uint8, lp, 4 + n) if lp else np.full(N, m0, np.uint8)
        self.w = np.frombuffer(b, np.dtype(dt), nw, 4 + n + lp)
        self.full = nw == N

    def num(self, lo=0, hi=None):
        """float64 の列（無い所は nan）。lo〜hi の行だけなら、そこだけ直す"""
        m, w = self.m[lo:hi], self.w
        if self.full:
            w = w[lo:hi]
        elif lo or hi is not None:
            i = np.count_nonzero(self.m[:lo] == HAS)
            w = w[i:i + np.count_nonzero(m == HAS)]
        if self.kind == "d":
            w = w / 10**self.aux
        elif self.kind == "s":
            w = np.array([float(json.loads(x)) for x in self.aux] or [0.0])[w]
        if self.full:
            return w.astype(np.float64, copy=False)
        out = np.full(len(m), np.nan)
        out[m == HAS] = w
        out[m == NEG] = -0.0
        return out

    def items(self):
        """元の値を頭から順に（項目が無い所は _na）"""
        q = [json.loads(x) for x in self.aux] if self.kind == "s" else None
        j = 0
        for i in range(0, len(self.m), 1 << 16):
            m = self.m[i:i + (1 << 16)]
            c = int((m == HAS).sum())
            w = self.w[j:j + c]
            j += c
            if self.kind == "d":
                w = w / 10**self.aux
            w = w.tolist()
            if q is not None:
                w = [q[x] for x in w]
            elif self.kind == "q":
                w = [str(x).zfill(self.aux) for x in w]
            t = iter(w)
            for x in m.tolist():
                yield next(t) if x == HAS else None if x == NONE else -0.0 if x == NEG else _na


class _Na:
    pass


_na = _Na()


# ---- .tbl の本体
def pack_lines(lines, sha=""):
    """行の並び → bytes。行は {…, "h": [{…}]}（本体）か [rid, {馬番: {…}}]（cand / chokyo）。空行は飛ばす"""
    R, H = collections.defaultdict(list), collections.defaultdict(list)
    rk, hk, memo = {}, {}, {}                                # 項目の並び方 → 番号
    nr = nh = 0
    pair = None

    def add(T, d, n):
        for k, v in d.items():
            c = T[k]
            if len(c) < n:
                c.extend([_na] * (n - len(c)))              # 途中から出てきた項目
            c.append(memo.setdefault(v, v) if type(v) is float and v else v)
    for x in lines:
        if not x.strip():
            continue
        r = json.loads(x)
        if pair is None:
            pair = isinstance(r, list)
        hs = r[1].items() if pair else ((None, h) for h in r["h"])
        n0 = nh
        for num, h in hs:
            H["#keys"].append(hk.setdefault(tuple(h), len(hk)))
            if pair:
                H["#num"].append(num)
            add(H, h, nh)
            nh += 1
        r = {"rid": r[0]} if pair else r
        R["#keys"].append(rk.setdefault(tuple(r), len(rk)))
        R["#h"].append(nh - n0)
        add(R, {k: v for k, v in r.items() if k != "h"}, nr)
        nr += 1
    out, idx, at = [], {}, 0
    for t, T, n in (("R", R, nr), ("H", H, nh)):
        for k in list(T):
            c = T.pop(k)
            b = _enc(c + [_na] * (n - len(c)))
            idx[f"{t}.{k}"] = [at, len(b)]
            out.append(b)
            at += len(b)
    body = b"".join(out)
    head = _comp(json.dumps({"pair": bool(pair), "rkeys": list(rk), "hkeys": list(hk), "sha256": sha, "cols": idx, "n": [nr, nh],
                             "body": hashlib.sha256(body).hexdigest()}, ensure_ascii=False).encode())
    return MAGIC + len(head).to_bytes(4, "little") + hashlib.sha256(head).digest() + head + body


class Table:
    def __init__(self, src):
        if not isinstance(src, bytes):
            with open(src, "rb") as f:
                src = f.read()
        n = int.from_bytes(src[8:12], "little")
        head = src[44:44 + n]
        self.body = memoryview(src)[44 + n:]
        if src[:8] != MAGIC or hashlib.sha256(head).digest() != src[12:44]:
            raise ValueError("壊れている（.tbl の頭）")
        self.h = json.loads(_decomp(head))
        if hashlib.sha256(self.body).hexdigest() != self.h["body"]:
            raise ValueError("壊れている（.tbl の中身）")

    def __contains__(self, k):
        return k in self.h["cols"]

    def __getitem__(self, k):
        a, n = self.h["cols"][k]
        return Col(bytes(self.body[a:a + n]))

    def lines(self):
        if not self.h["n"][0]:
            return
        C = {k: self[k].items() for k in self.h["cols"]}
        rk, hk, pair = self.h["rkeys"], self.h["hkeys"], self.h["pair"]
        hc = [(k[2:], v) for k, v in C.items() if k[:2] == "H." and k[2] != "#"]
        rc = [(k[2:], v) for k, v in C.items() if k[:2] == "R." and k[2] != "#"]
        for ki, nh in zip(C["R.#keys"], C["R.#h"]):
            r = {k: next(v) for k, v in rc}
            hs = []
            for _ in range(nh):
                q = hk[next(C["H.#keys"])]
                h = {k: next(v) for k, v in hc}
                hs.append((next(C["H.#num"]) if pair else None, {k: h[k] for k in q}))
            x = [r["rid"], dict(hs)] if pair else {k: [h for _, h in hs] if k == "h" else r[k] for k in rk[ki]}
            yield json.dumps(x, ensure_ascii=False) + "\n"


def _same(tab, path):
    h = hashlib.sha256()
    for x in tab.lines():
        h.update(x.encode("utf-8"))
    with open(path, "rb") as f:
        return h.hexdigest() == tab.h["sha256"] == _sha(f)


def pack_tbl(path):
    with open(path, "rb") as f:
        sha = _sha(f)
    with open(path, encoding="utf-8", newline="") as f:
        b = pack_lines(f, sha)
    if not _same(Table(b), path):
        sys.exit(f"戻すと元と違う（この形の JSONL は .tbl にできない）: {path}")
    with open(path + ".tbl.tmp", "wb") as f:
        f.write(b)
    os.replace(path + ".tbl.tmp", path + ".tbl")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 3 or sys.argv[1] not in ("zst", "tbl", "check", "back"):
        sys.exit(__doc__)
    bad = 0
    for p in sys.argv[2:]:
        mode = sys.argv[1]
        if mode in ("zst", "tbl"):
            (pack_zst if mode == "zst" else pack_tbl)(p)
            a, b = os.path.getsize(p), os.path.getsize(f"{p}.{mode}")
            print(f"{p}.{mode}  {a / 1e6:,.1f}MB → {b / 1e6:,.1f}MB（{a / max(b, 1):.1f}分の1）元と一致", flush=True)
            continue
        found = [p + s for s in (".zst", ".tbl") if os.path.exists(p + s)]
        if not found:
            sys.exit(f"圧縮した方が無い: {p}")
        for q in found:
            if mode == "check":
                try:
                    if q.endswith(".tbl"):
                        ok = _same(Table(q), p)
                    else:
                        with open(p, "rb") as a, io.BufferedReader(Whole(q), BLOCK) as b:
                            ok = _sha(a) == _sha(b)
                except Exception as e:                       # 壊れ方はいろいろある。どれも「違う」
                    ok = False
                    print("  ", e)
                bad += not ok
                print(("同じ  " if ok else "違う  ") + q, flush=True)
        if mode == "back" and not os.path.exists(p):
            with open(p + ".tmp", "wb") as o:
                if found[0].endswith(".zst"):
                    with open_bin(p) as i:
                        while b := i.read(BLOCK):
                            o.write(b)
                else:
                    for x in Table(found[0]).lines():
                        o.write(x.encode("utf-8"))
            os.replace(p + ".tmp", p)
            print("戻した", p)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
