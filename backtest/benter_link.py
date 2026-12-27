# -*- coding: utf-8 -*-
"""bt_jra.jsonl には馬の番号が無い。各馬の行に残っている「前走の跡」から、前走の行を探してつなぐ。
手がかり: 前走からの日数・距離の差・場替わり・前走の着順と人気・通算の出走/勝ち/連対の数・勝ってからの走数・馬齢。
全部が合う行が1つに決まり、しかも相手から見ても1つの時だけつなぐ。迷うものはつながない（材料は空になる）。
使い方: python backtest/benter_link.py   → backtest/nardata/benter_link.npz（2022年まで）
"""
import collections
import datetime
import json
import os
import re

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, "nardata")
DAY = re.compile(r'"d": ?"(\d{8})"')
SURF = {"芝": 0, "ダート": 1, "障害": 2}
END = "20221231"                                              # 2023年以降は読まない


def ordinal(d):
    return datetime.date(int(d[:4]), int(d[4:6]), int(d[6:8])).toordinal()


def main():
    R = {k: [] for k in ("rid", "day", "tc", "surf", "dist")}
    H = {k: [] for k in ("race", "num", "rk", "age", "wt", "wd", "pop", "cn", "win", "p2", "swin", "rest", "dchg", "tchg", "prk", "ppop")}
    with open(os.path.join(WORK, "bt_jra.jsonl"), encoding="utf-8") as f:
        for line in f:
            if DAY.search(line, 0, 200).group(1) > END:
                continue
            rc = json.loads(line)
            i = len(R["rid"])
            R["rid"].append(rc["rid"])
            R["day"].append(ordinal(rc["d"]))
            R["tc"].append(rc["tc"])
            R["surf"].append(SURF[rc["surf"]])
            R["dist"].append(rc["dist"] or 0)
            for h in rc["h"]:
                c = h["cn"] or 0
                H["race"].append(i)
                H["num"].append(int(h["n"]))
                H["cn"].append(c)
                H["win"].append(round((h["owr"] or 0) * c))
                H["p2"].append(round((h["o2r"] or 0) * c))
                for k in ("rk", "age", "wt", "wd", "pop", "swin", "rest", "dchg", "tchg", "prk", "ppop"):
                    H[k].append(-9999 if h[k] is None else int(h[k]))
    tc = np.array(R["tc"])
    R = {k: np.array(v) for k, v in R.items() if k not in ("tc", "rid")} | {"rid": np.array(R["rid"])}
    H = {k: np.array(v, np.int32) for k, v in H.items()}
    r = H["race"]
    day, dist = R["day"][r], R["dist"][r]
    N = len(r)
    has = H["cn"] > 0
    # 前走の側: 走り終えたあとの姿 → (日, 距離, 着順, 人気, 通算, 勝ち, 連対)
    at = collections.defaultdict(list)
    win1, p21 = H["win"] + (H["rk"] == 1), H["p2"] + (H["rk"] <= 2)
    for i, k in enumerate(zip(day.tolist(), dist.tolist(), H["rk"].tolist(), H["pop"].tolist(), (H["cn"] + 1).tolist(), win1.tolist(), p21.tolist())):
        at[k].append(i)
    sw = np.where(H["rk"] == 1, 0, np.maximum(H["swin"], 0) + 1)
    prev = np.full(N, -1, np.int64)
    cnt = collections.Counter()
    for i in np.flatnonzero(has).tolist():
        d = dist[i] - H["dchg"][i] if H["dchg"][i] != -9999 else 0
        k = (int(day[i] - H["rest"][i]), int(d), int(H["prk"][i]), int(H["ppop"][i]), int(H["cn"][i]), int(H["win"][i]), int(H["p2"][i]))
        c = [j for j in at.get(k, ()) if sw[j] == H["swin"][i] and (tc[r[j]] != tc[r[i]]) == (H["tchg"][i] == 1)]
        if len(c) > 1:                                        # 馬齢（年をまたぐと1つ増える）
            y = int(R["rid"][r[i]][:4]) - np.array([int(R["rid"][r[j]][:4]) for j in c])
            c = [j for j, g in zip(c, y) if H["age"][i] - H["age"][j] in (g, g + 1, g - 1)] if max(H["age"][i], 0) else c
        if len(c) > 1 and H["wt"][i] > 0 and H["wd"][i] != -9999:   # 馬体重 = 前走 + 増減
            w = [j for j in c if H["wt"][j] == H["wt"][i] - H["wd"][i]]
            c = w or c
        cnt["0" if not c else "1" if len(c) == 1 else "2+"] += 1
        if len(c) == 1:
            prev[i] = c[0]
    # 相手から見ても1つ
    u, n = np.unique(prev[prev >= 0], return_counts=True)
    dup = np.isin(prev, u[n > 1])
    cnt["取り合い"] = int(dup.sum())
    prev[dup] = -1
    ok = prev >= 0
    m = ok & (H["wt"] > 0) & (H["wd"] != -9999) & (H["wt"][prev] > 0)
    print(f"{len(R['rid']):,}R {N:,}頭 前走のある {has.sum():,}頭 {dict(cnt)}")
    y = np.array([int(x[:4]) for x in R["rid"]])[r]
    for a, b in ((1986, 2004), (2005, 2014), (2015, 2018), (2019, 2022)):
        v = has & (y >= a) & (y <= b)
        print(f"{a}〜{b}: つながった {100 * ok[v].mean():.2f}%  馬体重の引き算が合う {100 * (H['wt'][prev] == H['wt'] - H['wd'])[m & v].mean():.2f}%")
    np.savez(os.path.join(WORK, "benter_link.npz"), rid=R["rid"][r].astype(np.int64) if all(x.isdigit() for x in R["rid"]) else R["rid"][r], num=H["num"], prev=prev,
             surf=R["surf"][r], rk=H["rk"], cn=H["cn"], win=H["win"])


if __name__ == "__main__":
    main()
