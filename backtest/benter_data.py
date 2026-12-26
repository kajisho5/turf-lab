# -*- coding: utf-8 -*-
"""段階1以降で使う表を作る: 段階0の予測（benter_s0_jra.npz）に10分前・確定オッズを付ける。2019〜2022年だけ。
使い方: python backtest/benter_data.py 本体.tbl cand.tbl chokyo.tbl 時系列.txt
出力: backtest/nardata/benter_real.npz（公開リポには入れない）
"""
import json
import os
import sys

import numpy as np

import jra_matrix as JM

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, "nardata")


def main():
    M = JM.load(sys.argv[1:5])
    a = np.concatenate([[0], np.cumsum(M["n"])[:-1]])
    odds = {int(r): dict(zip(M["num"][i:i + m].astype(int).tolist(), M["odds"][i:i + m])) for r, i, m in zip(M["rid"], a, M["n"])}
    D = np.load(os.path.join(WORK, "benter_s0_jra.npz"))
    with open(os.path.join(HERE, "store", "discovery", "benter_s0_jra.json"), encoding="utf-8") as f:
        T = json.load(f)["T"]
    out, i, no = {k: [] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q", "o10", "ofin", "base")}, 0, 0
    for rid, day, m, has in zip(D["rid"], D["day"], D["n"], D["has"]):
        v = slice(i, i + m)
        i += m
        if day // 10000 < 2019 or not has or not (D["rk"][v] == 1).any():
            continue
        o = odds.get(int(rid), {})
        o = np.array([o[k][[1, 4]] if k in o else [np.nan, np.nan] for k in D["num"][v]])
        if not (o > 0).all():
            no += 1
            continue
        j = np.argsort(D["num"][v])
        z = D["score"][v] / T[str(day // 10000)]
        p = np.exp(z - z.max())
        q = 1 / o[:, 0]
        for k, x in (("rid", np.full(m, int(rid))), ("num", D["num"][v]), ("day", np.full(m, day)), ("rk", D["rk"][v]), ("tan", D["tan"][v]),
                     ("fuku", D["fuku"][v]), ("q", q / q.sum()), ("o10", o[:, 0]), ("ofin", o[:, 1]), ("base", p / p.sum())):
            out[k].append(np.asarray(x)[j])
    out = {k: np.concatenate(v) for k, v in out.items()}
    o = np.argsort(out["rid"], kind="stable")
    np.savez(os.path.join(WORK, "benter_real.npz"), **{k: v[o] for k, v in out.items()})
    print(f"{len(np.unique(out['rid'])):,}R {len(o):,}頭 オッズなしで外した {no}R")


if __name__ == "__main__":
    main()
