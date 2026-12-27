# -*- coding: utf-8 -*-
"""朝のAI（オッズなしの f）を、本当の朝にそろう材料だけで動かすと、どれだけ変わるか。2022年までだけで測る。
検証の表と、当日の朝で違うところは2つ（2026-12-27 に実物の出走表と突き合わせて確かめた）。
  ① 確定した成績は開催の翌日（月曜など）に出る。日曜の朝には、土曜の結果がまだ無い
  ② 同じコースの持ち時計（btf）の基準が、当日の馬場状態で選ばれていた。朝はまだ分からない
同じ木に、検証の表と朝の表を入れて比べる。木は、その年より前だけで学習したもの（benter_final.tree）。
使い方: python backtest/benter_morning.py build 元データ.txt 馬マスタ.txt    # 朝の表を作る（benter_morning.npz）
        python backtest/benter_morning.py score                            # 2019〜2022年で比べる
"""
import bisect
import collections
import datetime
import json
import os
import sys

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np                                                              # noqa: E402

import benter_feats2 as B2                                                      # noqa: E402
import jra_zst                                                                  # noqa: E402
from benter_span import WORK                                                    # noqa: E402
from build_jra_cand import MIN_BASE, S_TIME, med, t_run                         # noqa: E402
from build_jra_dataset import (R_DIRT_BABA, R_DIST, R_KEY, R_SIBA_BABA, R_TRACK, S_FIN, S_JK, S_KETTO,   # noqa: E402
                               S_KEY, S_TR, S_UMA, finish, num)

OUT = os.path.join(WORK, "benter_morning.npz")


def simple(D, raw, late):
    """騎手・調教師の通算3着内率（jkr・trr）と持ち時計（btf）。late=False は今の表と同じ数字になる（確かめに使う。
    今の表の jkr・trr は、同じ日の、レース番号が前のレースの結果まで入っている。いまのAIの表の作り方そのままで、朝にはそろわない）"""
    pos = {x: i for i, x in enumerate(zip(np.repeat(D["rid"], D["n"]).tolist(), D["num"].tolist()))}
    F = {c: np.full(len(pos), np.nan, np.float32) for c in ("jkr", "trr", "btf", "btf良")}
    ra, se = {}, collections.defaultdict(list)
    with jra_zst.open_bin(raw) as f:
        for x in f:
            if x[:2] == b"RA":
                ra[x[R_KEY]] = (num(x[R_DIST]), x[R_TRACK].decode("ascii", "replace")[:1], num(x[R_SIBA_BABA]), num(x[R_DIRT_BABA]))
            elif x[:2] == b"SE":
                se[x[S_KEY]].append((num(x[S_UMA]), bytes(x[S_KETTO]), finish(x), bytes(x[S_JK]).strip(), bytes(x[S_TR]).strip(), t_run(x[S_TIME]), num(x[S_FIN]), x[331:332] in (b"4", b"5")))
    J, T = collections.defaultdict(lambda: [0, 0]), collections.defaultdict(lambda: [0, 0])
    kf_, kc_, best = collections.defaultdict(list), collections.defaultdict(list), {}
    days = collections.defaultdict(list)
    now = lambda x: [(t, nm, x[2]) for t, nm in ((J, x[0]), (T, x[1])) if nm]      # noqa: E731

    def add(x):
        for t, nm, hit in now(x):
            t[nm][0] += 1
            t[nm][1] += hit
    for k in se:
        days[k[:8]].append(k)
    wait = []

    def settle(done):
        for x in done[0]:
            add(x)
        for a, b, t in done[1]:
            bisect.insort(kf_[a], t)
            bisect.insort(kc_[b], t)

    for d8 in sorted(days):
        day = datetime.date(int(d8[:4]), int(d8[4:6]), int(d8[6:])).toordinal()
        if wait and (not late or day - wait[-1][0] >= 3):
            for _, x in wait:
                settle(x)
            wait = []
        done = ([], [])
        for k in sorted(days[d8], key=lambda k: k[14:16]):          # レース番号の順（同じ番号は、元データに出てきた順）
            r = ra.get(k)
            live = [x for x in se[k] if x[2]]
            if not r or len(live) < 5:
                continue
            dist, tr, sb, db = r
            rid = k[:10] + k[14:16]
            rid = int(rid) if rid.isdigit() else None
            going = sb if tr == "1" else db
            run = bool(dist) and tr in ("1", "2")
            kf, kc = (k[8:10], dist, tr, going), (k[8:10], dist, tr)

            def pick(kf):
                bl = kf_.get(kf, ())
                bl = bl if len(bl) >= MIN_BASE else kc_.get(kc, ())
                return med(bl) if len(bl) >= MIN_BASE else None
            if run:                                                  # 朝は馬場状態が分からない: 全部の馬場の基準（btf）か、良の基準（btf良）
                b1, b2 = (med(kc_[kc]) if len(kc_.get(kc, ())) >= MIN_BASE else None, pick(kc + (1,))) if late else (pick(kf),) * 2
            for u, h, fin, jk, t_, tm, _, _ in [x for x in se[k] if x[2] or x[7]]:      # 競走中止・失格の馬の材料も作る（実績には足さない）
                i = pos.get((rid, u))
                if i is not None:
                    for c, t, nm in (("jkr", J, jk), ("trr", T, t_)):
                        e = t.get(nm, (0, 0))
                        if e[0] >= 50:
                            F[c][i] = round(e[1] / e[0], 4)
                    b = best.get((h,) + kc)
                    if run and b:
                        for c, x in (("btf", b1), ("btf良", b2)):
                            if x:
                                F[c][i] = round((x - b) / (dist / 200), 3)
                if late and fin:
                    done[0].append((jk, t_, fin <= 3))
            if not late:
                for x in live:
                    add((x[3], x[4], x[2] <= 3))
            if run:
                for u, h, fin, jk, t_, tm, f1, _ in live:
                    if tm and (best.get((h,) + kc) is None or tm < best[(h,) + kc]):
                        best[(h,) + kc] = tm
                    if f1 == 1 and tm:
                        done[1].append((kf, kc, tm))
        wait.append((day, done))
    return F


def build(raw, um):
    from benter_s0 import F31
    D = np.load(os.path.join(WORK, "benter_x.npz"))
    m = np.repeat(D["day"], D["n"]) >= 20190101
    Z = np.load(os.path.join(WORK, "benter_feats.npz"))
    now = {"jkr": D["X"][:, F31.index("jkr")], "trr": D["X"][:, F31.index("trr")], "btf": Z["btf"]}
    F = simple(D, raw, False)
    for c, x in now.items():
        a, b = F[c][m], x[m]
        d = np.nanmax(np.abs(a - b))
        print(c, "今の表と違う馬", int((~((a == b) | (np.isnan(a) & np.isnan(b)))).sum()), "最大の差", float(d), flush=True)
    F = simple(D, raw, True)
    G = B2.build(D, raw, um, late=True)
    np.savez(OUT, **F, **{c: G[c] for g in "HJRKAPO" for c in B2.COLS[g]})


def score():
    import lightgbm as lgb
    sys.argv = ["x", "none"]
    import benter_final as BF
    import benter_judge as J
    import benter_s2 as S2
    G = BF.G
    G.load()
    X, _, names = G.matrix(BF.MARK)
    M = np.load(OUT)
    day = np.repeat(S2.table()["day"], G.T["n"])
    k = (day >= 20190101) & (day <= 20221231)
    late = {c: M[c][k] for c in M.files if c not in ("btf", "btf良")}
    X, yr = X[k], day[k] // 10000
    rid, num_ = np.repeat(G.T["rid"], G.T["n"])[k], G.T["num"][k]

    def swap(cs):
        Y = X.copy()
        for c, v in cs.items():
            Y[:, names.index(c)] = v
        return Y
    A = {"検証の表": X, "①日曜に土曜の結果なし": swap(late), "②持ち時計を馬場なしで": swap({"btf": M["btf"][k]}), "②持ち時計を良で": swap({"btf": M["btf良"][k]}),
         "②持ち時計を空に": swap({"btf": np.nan}), "①＋②馬場なし（本当の朝）": swap({**late, "btf": M["btf"][k]})}
    same = {c: float(np.mean((X[:, names.index(c)] == v) | (np.isnan(X[:, names.index(c)]) & np.isnan(v)))) for c, v in late.items()}
    print("①で値が変わらない馬の割合（小さい順）", {c: round(v, 3) for c, v in sorted(same.items(), key=lambda x: x[1])[:12]})
    R = np.load(os.path.join(WORK, "benter_real.npz"))
    t = J.Truth(*[R[c] for c in ("rid", "num", "day", "rk", "tan", "fuku", "q")])
    P = {}
    for a, Y in A.items():
        z = np.zeros(len(Y))
        for y in range(2019, 2023):
            i = yr == y
            for s in G.SEEDS:
                z[i] += lgb.Booster(model_file=os.path.join(BF.FIN, f"f_{y - 1}_{s}.txt")).predict(Y[i], num_threads=4) / len(G.SEEDS)
        o = np.lexsort((num_, rid))
        st, r = J.seg(rid[o])
        P[a] = S2.as_pred(rid[o], num_[o], S2.softmax(z[o], st, r), t)
    st, _ = J.seg(t.rid)
    boot = J.Boot(t.day[st])
    sun = np.array([datetime.date(int(d) // 10000, int(d) // 100 % 100, int(d) % 100).weekday() != 5 for d in t.day[st]])
    base, out = None, {"レース": len(st), "結果": {}}
    for a, p in P.items():
        q, m = J.aligned(p, t)
        L, V = J.win_loss(q, t), np.column_stack((t.tan[m], t.fuku[m], 100.0 * (t.rk[m] <= 3)))
        row = {"損失": round(float(L.mean()), 4), "単・複・3着内": [round(float(v), 2) for v in V.mean(0)]}
        if base is None:
            base = (L, V, m)
        else:
            row |= {"損失の差": [round(float(v), 5) for v in boot.ci(L - base[0])], "単の差": [round(float(v), 2) for v in boot.ci(V[:, 0] - base[1][:, 0])],
                    "複の差": [round(float(v), 2) for v in boot.ci(V[:, 1] - base[1][:, 1])], "3着内の差": [round(float(v), 2) for v in boot.ci(V[:, 2] - base[1][:, 2])],
                    "◎が同じレース": round(float((np.flatnonzero(m) == np.flatnonzero(base[2])).mean()), 4), "土曜以外だけの損失の差": round(float((L - base[0])[sun].mean()), 5)}
        out["結果"][a] = row
        print(a, row, flush=True)
    with open(os.path.join(HERE, "store", "discovery", "benter_morning.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    build(*ARGS[1:3]) if ARGS[0] == "build" else score()
