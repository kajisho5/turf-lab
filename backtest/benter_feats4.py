# -*- coding: utf-8 -*-
"""騎手の材料3つ（枠の得意・人気薄での強さ・ここ1か月の調子）。決まりは PREREG_benter_s2d_20261227.md。
どれも、そのレースの前の開催日までの情報だけで作る。過去のレースの人気は使うが、当日のオッズと人気は使わない。
使い方: python backtest/benter_feats4.py 元データ.txt      → benter_feats4.npz（並びは benter_x.npz の行と同じ）
"""
import collections
import datetime
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jra_zst                                                                  # noqa: E402
from benter_feats2 import NAN, Rate                                             # noqa: E402
from benter_span import END, WORK                                               # noqa: E402
from build_jra_dataset import R_TRACK, S_ABN, S_KEY, S_UMA, S_WK, num           # noqa: E402

COLS = {"Q1": ["q_z", "q_g", "q_gw", "q_gn"], "Q2": ["q_l", "q_lw", "q_ln", "q_a", "q_aw"], "Q3": ["q_m", "q_me", "q_mn"]}
HALF, SHRINK, DAYS, SHRINK_M, ENOUGH = 1095, 50, 30, 20, 200


def zone(wk, u, top):
    """0 内（1〜3枠） 1 中（4〜6枠） 2 外（7〜8枠） 3 大外（一番外の馬番）"""
    return 3 if u == top else 0 if wk <= 3 else 1 if wk <= 6 else 2


def field(n):
    return 0 if n <= 9 else 1 if n <= 13 else 2


def read(raw):
    flat, se = set(), collections.defaultdict(list)
    with jra_zst.open_bin(raw) as f:
        for x in f:
            if x[11:15] > END.encode() or not b"01" <= x[19:21] <= b"10":
                continue
            k = bytes(x[S_KEY])
            if x[:2] == b"RA":
                if x[R_TRACK][:1] in (b"1", b"2"):
                    flat.add(k)
            elif x[:2] == b"SE":
                fin = num(x[334:336]) or (99 if x[S_ABN] in (b"4", b"5") else None)
                if fin:
                    se[k].append((num(x[S_UMA]), num(x[S_WK]) or 0, fin, bytes(x[296:301]), num(x[363:365]) or 0))
    return {k: v for k, v in se.items() if k in flat and len(v) >= 5}


def build(D, raw, late=False):
    pos = {x: i for i, x in enumerate(zip(np.repeat(D["rid"], D["n"]).tolist(), D["num"].tolist()))}
    F = {c: np.full(len(pos), np.nan, np.float32) for v in COLS.values() for c in v}
    by_day = collections.defaultdict(list)
    SE = read(raw)
    for k in SE:
        by_day[k[:8]].append(k)
    want = collections.defaultdict(lambda: [0, 0, 0])                 # (人気, 頭数の区分) → [頭数, 3着内, 1着]
    res, rate = Rate(HALF), Rate(365)                                 # 見込みとの差の合計／3着内の回数
    month = collections.defaultdict(collections.deque)                # 騎手 → 直近の騎乗 (日, 3着内, 見込みとの差)

    def settle(day, done):
        for rows in done:                                             # 見込みは前の日までの表で出してから、この日のぶんを足す
            b = field(len(rows))
            top = max(r[0] for r in rows)
            for u, wk, fin, j, pop in rows:
                a, w = fin <= 3, fin == 1
                e = want.get((pop, b)) if pop else None
                rate.add("all", day, a, w)
                rate.add(j, day, a, w)
                d = None
                if e and e[0] >= ENOUGH:
                    d = a - e[1] / e[0]
                    for key in ([j, (j, zone(wk, u, top))] + ([(j, "薄")] if pop >= 6 else [])):
                        res.add(key, day, d, w - e[2] / e[0])
                month[j].append((day, a, d))
        for rows in done:
            for u, wk, fin, j, pop in rows:
                if pop:
                    e = want[pop, field(len(rows))]
                    e[0], e[1], e[2] = e[0] + 1, e[1] + (fin <= 3), e[2] + (fin == 1)

    wait = []
    for d8 in sorted(by_day):
        day = datetime.date(int(d8[:4]), int(d8[4:6]), int(d8[6:8])).toordinal()
        if wait and (not late or day - wait[-1][0] >= 3):
            for x in wait:
                settle(*x)
            wait = []
        for k in by_day[d8]:
            rid = k[:10] + k[14:16]
            rid = int(rid) if rid.isdigit() else None
            rows = SE[k]
            top = max(r[0] for r in rows)
            for u, wk, _, j, _ in rows:
                i = pos.get((rid, u))
                if i is None:
                    continue
                mean = lambda key: tuple(v / (e[0] + SHRINK) for e in [res.get(key, day)] for v in e[1:])      # noqa: E731
                z = zone(wk, u, top)
                a, g, w = mean(j), mean((j, z)), mean((j, "薄"))
                m = month[j]
                while m and m[0][0] < day - DAYS:
                    m.popleft()
                r1 = rate.rate(j, day, rate.rate("all", day, .21, 1), 50)
                n = len(m)
                v = {"q_z": z, "q_g": g[0] - a[0], "q_gw": g[1] - a[1], "q_gn": math.log1p(res.get((j, z), day)[0]),
                     "q_l": w[0], "q_lw": w[1], "q_ln": math.log1p(res.get((j, "薄"), day)[0]), "q_a": a[0], "q_aw": a[1],
                     "q_m": (sum(x[1] for x in m) + SHRINK_M * r1) / (n + SHRINK_M) - r1, "q_me": sum(x[2] or 0 for x in m) / (n + SHRINK_M), "q_mn": math.log1p(n)}
                for c, x in v.items():
                    F[c][i] = x if x is not None else NAN
        wait.append((day, [SE[k] for k in by_day[d8]]))
    return F


def main():
    D = np.load(os.path.join(WORK, "benter_x.npz"))
    F = build(D, sys.argv[1])
    np.savez(os.path.join(WORK, "benter_feats4.npz"), **F)
    m = np.repeat(D["day"], D["n"]) >= 20160101
    for g, cs in COLS.items():
        print(g, {c: [round(float(np.isnan(F[c][m]).mean()), 3), round(float(np.nanmean(F[c][m])), 4), round(float(np.nanstd(F[c][m])), 4)] for c in cs})


if __name__ == "__main__":
    main()
