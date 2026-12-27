# -*- coding: utf-8 -*-
"""ある騎手の「大外で人気薄」の成績を、同じ条件の全騎手と比べて数える（中央の平地・10頭以上）。
大外＝出走した馬の中で一番外の馬番。人気薄＝単勝6番人気以下。競走中止・失格は、買っていれば外れなので騎乗に数える。
使い方: python backtest/jockey_case.py 騎手コード 終わりの日 元データ.txt [元データ.txt ...]
"""
import collections
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jra_zst                                                                  # noqa: E402
from build_jra_dataset import H_FUKU, H_TAN, R_DIST, R_TRACK, S_ABN, S_KETTO, blocks, num   # noqa: E402

KEY = slice(11, 27)


def table(paths, end):
    """1頭1行: 日・騎手・人気・大外か・8枠か・着順・単と複の払戻"""
    ra, hr, se = {}, {}, collections.defaultdict(dict)
    for p in paths:
        with jra_zst.open_bin(p) as f:
            for x in f:
                if x[2:3] not in (b"7", b"2") or x[11:19] > end or not b"01" <= x[19:21] <= b"10":
                    continue
                k = bytes(x[KEY])
                if x[:2] == b"RA" and x[2:3] == b"7":
                    ra[k] = x[R_TRACK][:1] in (b"1", b"2") and bool(num(x[R_DIST]))
                elif x[:2] == b"HR":
                    hr[k] = (blocks(x, *H_TAN), blocks(x, *H_FUKU))
                elif x[:2] == b"SE" and x[2:3] == b"7":
                    se[k][bytes(x[S_KETTO])] = (num(x[28:30]), bytes(x[296:301]), num(x[363:365]), num(x[27:28]), num(x[334:336]) or 0, x[S_ABN])
    out = []
    for k, hs in se.items():
        hs = [h for h in hs.values() if h[4] or h[5] in (b"4", b"5")]
        if not ra.get(k) or k not in hr or not hr[k][0] or len(hs) < 10:
            continue
        top = max(h[0] for h in hs)
        for u, j, pop, wk, fin, _ in hs:
            out.append((int(k[:8]), int(j) if j.isdigit() else 0, pop or 0, u == top, wk == 8, fin or 99, hr[k][0].get(str(u), 0), hr[k][1].get(str(u), 0)))
    return np.array(out, np.int64)


def main():
    j, end = int(sys.argv[1]), sys.argv[2].encode()
    T = table(sys.argv[3:], end)
    T = T[T[:, 0] >= int(T[T[:, 1] == j, 0].min())]                 # その騎手が乗り始めてから
    day, jk, pop, out, w8, fin, tan, fuku = T.T
    V = np.column_stack((100.0 * (fin == 1), 100.0 * (fin <= 3), tan, fuku))
    ud, di = np.unique(day, return_inverse=True)
    W = np.random.default_rng(20261227).multinomial(len(ud), np.full(len(ud), 1 / len(ud)), 10000).astype(float)

    def ci(m):
        n = np.bincount(di[m], minlength=len(ud)).astype(float)
        return np.column_stack([W @ np.bincount(di[m], V[m, i], len(ud)) / np.maximum(W @ n, 1) for i in range(4)])
    R = {"騎手コード": j, "期間": [int(day.min()), int(day.max())], "欄": ["勝率", "3着内率", "単勝回収率", "複勝回収率"]}
    for name, c in (("大外×6番人気以下", (out == 1) & (pop >= 6)), ("8枠×6番人気以下", (w8 == 1) & (pop >= 6)), ("大外×10番人気以下", (out == 1) & (pop >= 10)),
                    ("大外以外×6番人気以下", (out == 0) & (pop >= 6)), ("大外×1〜5番人気", (out == 1) & (pop >= 1) & (pop <= 5))):
        a, b = c & (jk == j), c & (jk != j)
        # 人気の並びの違いをそろえる: ほかの騎手を、この騎手と同じ人気の割合に重み付けした平均
        w = np.bincount(pop[a], minlength=19)[:19] / max(a.sum(), 1)
        same = sum(w[p] * V[b & (pop == p)].mean(0) for p in range(1, 19) if w[p] and (b & (pop == p)).any())
        x, y = ci(a), ci(b)
        q = lambda z: [[round(float(v), 1) for v in np.percentile(z[:, i], [2.5, 97.5])] for i in range(4)]      # noqa: E731
        R[name] = {"騎乗": int(a.sum()), "1着": int((fin[a] == 1).sum()), "3着内": int((fin[a] <= 3).sum()), "この騎手": [round(float(v), 1) for v in V[a].mean(0)], "誤差": q(x),
                   "ほかの騎手": [round(float(v), 1) for v in V[b].mean(0)], "ほかの騎手の数": int(b.sum()), "人気をそろえたほかの騎手": [round(float(v), 1) for v in same],
                   "差": [round(float(v), 1) for v in V[a].mean(0) - V[b].mean(0)], "差の誤差": q(x - y)}
        if name == "大外×6番人気以下":
            yr = day // 10000
            R["年ごと［騎乗・1着・3着内・単・複］"] = {int(v): [int((a & (yr == v)).sum()), int((fin[a & (yr == v)] == 1).sum()), int((fin[a & (yr == v)] <= 3).sum()),
                                              *[round(float(z), 1) for z in V[a & (yr == v)][:, 2:].mean(0)]] for v in np.unique(yr[a])}
            R["1着の払戻（大きい順）"] = sorted(tan[a & (fin == 1)].tolist(), reverse=True)
    print(json.dumps(R, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
