# -*- coding: utf-8 -*-
"""次に試す候補の材料: 時計指数を「何走前まで数えるか」（条件4つ × 直近1・3・5・10走と全走）。参考に測るだけで、設計図の一覧（benter_items.py）には入れていない。
時計指数の作り方と、結果を翌日から足す決まりは benter_feats2.py と同じ。
使い方: python backtest/benter_feats3.py 元データ.txt 馬マスタ.txt      → nardata/benter_feats3.npz
"""
import bisect
import collections
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_feats2 as B                       # noqa: E402
from build_jra_cand import MIN_BASE, med        # noqa: E402

RUNS = {"1": 1, "3": 3, "5": 5, "10": 10, "z": None}
COLS = {k: [f"n_{c}{k}" for c in "adjs"] for k in RUNS}


def main():
    D = np.load(os.path.join(B.WORK, "benter_x.npz"))
    pos = {x: i for i, x in enumerate(zip(np.repeat(D["rid"], D["n"]).tolist(), D["num"].tolist()))}
    F = {c: np.full(len(pos), np.nan, np.float32) for v in COLS.values() for c in v}
    RA, SE, _ = B.read(sys.argv[1], sys.argv[2])
    base_f, base_c, past = collections.defaultdict(list), collections.defaultdict(list), collections.defaultdict(list)
    by_day = collections.defaultdict(list)
    for k in SE:
        by_day[k[:8]].append(k)
    for d8 in sorted(by_day):
        done = []
        for k in sorted(by_day[d8]):
            sf, dist, track, going = RA.get(k, (None, None, "", None))[:4]
            if sf not in (0, 1) or not dist:
                continue
            jyo, rid = k[8:10], k[:10] + k[14:16]
            rid = int(rid) if rid.isdigit() else None
            keys = [("a", 0), ("d", dist), ("j", jyo), ("s", sf)]
            for r in SE[k]:
                i = pos.get((rid, r[0]))
                if i is not None:
                    for key in keys:
                        v = past.get((r[1],) + key)
                        if v:
                            for nm, n in RUNS.items():
                                w = v[-n:] if n else v
                                F[f"n_{key[0]}{nm}"][i] = sum(w) / len(w)
            kf, kc = (jyo, dist, track[:1], going), (jyo, dist, track[:1])
            bl = base_f[kf] if len(base_f[kf]) >= MIN_BASE else base_c[kc]
            done.append((SE[k], keys, kf, kc, dist, med(bl) if len(bl) >= MIN_BASE else None))
        for rows, keys, kf, kc, dist, base in done:
            for r in rows:
                if base and r[9]:
                    for key in keys:
                        past[(r[1],) + key].append((base - r[9]) / (dist / 200))
                if r[2] == 1 and r[9]:
                    bisect.insort(base_f[kf], r[9])
                    bisect.insort(base_c[kc], r[9])
    np.savez(os.path.join(B.WORK, "benter_feats3.npz"), **F)
    G = np.load(os.path.join(B.WORK, "benter_feats2.npz"))                     # 同じ中身の列が、前に作ったものと合うか
    for a, b in (("n_az", "c_s_az"), ("n_d3", "c_s_d3"), ("n_jz", "c_s_jz"), ("n_s3", "c_s_s3")):
        x, y = F[a], G[b]
        print(a, b, "同じ割合", float(np.mean((x == y) | (np.isnan(x) & np.isnan(y)) | (np.abs(x - y) < 1e-4))))


if __name__ == "__main__":
    main()
