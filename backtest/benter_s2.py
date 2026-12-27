# -*- coding: utf-8 -*-
"""Benter型移行 段階2: オッズを使わない基礎モデル f（中央）。決まりは PREREG_benter_s2_20261227.md。
使い方: python backtest/benter_s2.py train S|P|S0   # 年ごとに学習して 2016〜2022年を予測（S0＝ラベルを並べ替えた対照）
        python backtest/benter_s2.py score           # 採点（2019〜2022年）
        python backtest/benter_s2.py chain           # 材料を1種類ずつ足して競わせる（PREREG_benter_s2b_20261227.md）
"""
import json
import os
import sys

import lightgbm as lgb
import numpy as np
from scipy.optimize import minimize_scalar

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_judge as J   # noqa: E402
import benter_s0 as S0     # noqa: E402
from benter_span import END, WORK   # noqa: E402

P = {"learning_rate": 0.05, "num_leaves": 31, "min_data_in_leaf": 100, "feature_fraction": 0.8, "bagging_fraction": 0.8, "bagging_freq": 1,
     "lambda_l2": 5, "verbose": -1, "num_threads": 2, "force_row_wise": True, "deterministic": True, "metric": "None"}


def table():
    """31列の表。初回だけ作って手元に置く"""
    path = os.path.join(WORK, "benter_x.npz")
    if not os.path.exists(path):
        # 2023年からは、中央のレース（払戻の記録がある）だけ。混ざっている地方・海外のレースは入れない
        R = [r for r in S0.races("jra", "20050101", END + "1231") if r["d"] <= "20221231" or r["has"]]
        np.savez(path, X=np.vstack([r["X"] for r in R]).astype(np.float32), n=np.array([len(r["rk"]) for r in R]), rk=np.concatenate([r["rk"] for r in R]),
                 day=np.array([int(r["d"]) for r in R]), rid=np.array([int(r["rid"]) for r in R]), num=np.array([int(u) for r in R for u in r["n"]]))
    return np.load(path)


def softmax(z, st, r):
    e = np.exp(z - np.maximum.reduceat(z, st)[r])
    return e / np.add.reduceat(e, st)[r]


def objective(st, r, rk, w, depth):
    """1着〜depth着を順に当てる損失の傾き。同着・欠けのある段は使わない"""
    steps, left = [], np.ones(len(rk), bool)
    for j in range(1, depth + 1):
        y = rk == j
        ok = (np.add.reduceat(y.astype(int), st) == 1)[r]
        steps.append((y & ok, left & ok))
        left = left & ~y

    def f(z, _):
        g, h = np.zeros(len(z)), np.full(len(z), 1e-6)
        for y, m in steps:
            e = np.where(m, np.exp(z - np.maximum.reduceat(z, st)[r]), 0)
            p = e / np.maximum(np.add.reduceat(e, st)[r], 1e-300)
            g += p - y
            h += p * (1 - p)
        return g * w, h * w
    return f


def loss(p, rk, st):
    y = rk == 1
    k = np.add.reduceat(y.astype(float), st)
    x = -np.add.reduceat(np.where(y, np.log(np.clip(p, 1e-300, 1)), 0), st)
    return (x[k > 0] / k[k > 0]).mean()


def train(name, groups=(), shuffle=False):
    D = table()
    X = D["X"]
    if groups:
        import benter_feats as BF
        Z = np.load(os.path.join(WORK, "benter_feats.npz"))
        X = np.column_stack([X] + [Z[c] for g in groups for c in getattr(BF, g)])
    n, rk, day = D["n"], D["rk"].copy(), D["day"]
    yr = day // 10000
    ry = np.repeat(yr, n)
    st, r = J.seg(np.repeat(np.arange(len(n)), n))
    if shuffle:                                                # レース内で着順を並べ替える
        g = np.random.default_rng(77)
        rk = rk[np.lexsort((g.random(len(rk)), r))]
    out = np.full(len(rk), np.nan)
    its = {}
    for Y in range(2019 if shuffle else 2016, 2023):
        a, b, c = (ry >= Y - 11) & (ry <= Y - 2), ry == Y - 1, ry == Y
        sa, ra = J.seg(r[a])
        sb, rb = J.seg(r[b])
        w = 0.5 ** ((Y - 1 - ry[a]) / 3)
        dtr = lgb.Dataset(X[a], np.zeros(a.sum()), params=P, free_raw_data=False).construct()
        dva = lgb.Dataset(X[b], np.zeros(b.sum()), reference=dtr, params=P, free_raw_data=False).construct()
        f = objective(sa, ra, rk[a], w, 3 if name == "P" else 1)
        z = np.zeros(c.sum())
        seeds = (1,) if shuffle else (1, 2, 3)
        for s in seeds:
            m = lgb.train({**P, "seed": s, "objective": f}, dtr, 600, valid_sets=[dva],
                          feval=lambda v, _: ("loss", loss(softmax(v, sb, rb), rk[b], sb), False), callbacks=[lgb.early_stopping(50, verbose=False)])
            z += m.predict(X[c], num_iteration=m.best_iteration, raw_score=True) / len(seeds)
            its.setdefault(Y, []).append(m.best_iteration)
        out[c] = z
        print(name, Y, its[Y], flush=True)
    k = ry >= 2016
    np.savez(os.path.join(WORK, f"benter_f_{name}.npz"), rid=np.repeat(D["rid"], n)[k], num=D["num"][k], rk=D["rk"][k], year=ry[k], z=out[k])


def prob(name):
    """温度を「それより前の年」だけで当てて確率にする。{(rid, 馬番) の順に並べた表}"""
    D = np.load(os.path.join(WORK, f"benter_f_{name}.npz"))
    o = np.lexsort((D["num"], D["rid"]))
    rid, num, rk, yr, z = (D[k][o] for k in ("rid", "num", "rk", "year", "z"))
    st, r = J.seg(rid)
    p, T = np.full(len(z), np.nan), {}
    for Y in range(2019, 2023):
        tr = (yr < Y) & np.isfinite(z)
        T[Y] = 1.0
        if tr.any():
            s_, r_ = J.seg(rid[tr])
            T[Y] = float(minimize_scalar(lambda t: loss(softmax(z[tr] / t, s_, r_), rk[tr], s_), bounds=(.3, 3), method="bounded").x)
        te = yr == Y
        s_, r_ = J.seg(rid[te])
        p[te] = softmax(z[te] / T[Y], s_, r_)
    return rid, num, p, T


def as_pred(rid, num, p, t):
    """採点するレースだけを取り出して、判定器に渡す形にする"""
    k = np.isin(rid, t.rid)
    rid, num, p = rid[k], num[k], p[k]
    st, r = J.seg(rid)
    top = np.zeros(len(p), int)
    top[np.lexsort((-p, r))[st]] = 1
    return J.Pred(rid, num, p, top)


def chain(t, boot):
    """材料を1種類ずつ足す。良くなった時だけ残す"""
    best, kept, log = "S", [], []
    yr = t.day[J.seg(t.rid)[0]] // 10000

    def load(k):
        rid, num, p, _ = prob(k)
        return as_pred(rid, num, p, t)
    for g in ("G1", "G2", "G3", "G4"):
        name = "S+" + "+".join(kept + [g])
        if not os.path.exists(os.path.join(WORK, f"benter_f_{name}.npz")):
            train(name, kept + [g])
        b, c = load(best), load(name)
        v = J.judge(b, c, t, boot, roi=False)
        e = J.win_loss(J.aligned(c, t)[0], t) - J.win_loss(J.aligned(b, t)[0], t)
        m = J.aligned(c, t)[1]
        row = {"候補": name, "基準": best, "判定": v.result, "損失": round(v.detail["損失 候補"], 4), "差": [round(x, 4) for x in v.detail["損失の差"]],
               "年ごとの差": {int(y): round(float(e[yr == y].mean()), 4) for y in np.unique(yr)}, "単複3着内": [round(float(x), 2) for x in
               (t.tan[m].mean(), t.fuku[m].mean(), 100 * (t.rk[m] <= 3).mean())], "警告": v.warn}
        log.append(row)
        print(row, flush=True)
        if v.result == "採用":
            best, kept = name, kept + [g]
    train("final0", kept, shuffle=True)
    fin = {}
    P_ = {"一様": as_pred(t.rid, t.num, 1 / np.repeat(np.diff(np.r_[J.seg(t.rid)[0], len(t.rid)]), np.diff(np.r_[J.seg(t.rid)[0], len(t.rid)])), t),
          "現行": as_pred(t.rid, t.num, np.load(os.path.join(WORK, "benter_real.npz"))["base"], t), "市場": as_pred(t.rid, t.num, t.q, t)}
    for b, c in (("一様", best), ("現行", best), ("市場", best), ("一様", "final0")):
        v = J.judge(P_[b], load(c), t, boot, roi=False)
        fin[f"{c} 対 {b}"] = [v.result, [round(x, 4) for x in v.detail["損失の差"]], v.warn]
        print(f"{c} 対 {b}", fin[f"{c} 対 {b}"], flush=True)
    with open(os.path.join(HERE, "store", "discovery", "benter_s2b.json"), "w", encoding="utf-8") as f:
        json.dump({"残した材料": kept, "best": best, "経過": log, "最後": fin}, f, ensure_ascii=False, indent=1)


def main():
    if ARGS[0] == "train":
        return train(ARGS[1], shuffle=ARGS[1] == "S0")
    D = np.load(os.path.join(WORK, "benter_real.npz"))
    t = J.Truth(*[D[k] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q")])
    st, r = J.seg(t.rid)
    boot = J.Boot(t.day[st])
    if ARGS[0] == "chain":
        return chain(t, boot)
    uni = as_pred(t.rid, t.num, 1 / np.diff(np.r_[st, len(r)])[r], t)
    P_ = {"一様": uni, "現行": as_pred(t.rid, t.num, D["base"], t), "市場": as_pred(t.rid, t.num, t.q, t)}
    res = {"T": {}, "損失": {}, "判定": {}}
    for k in ("S", "P", "S0"):
        if os.path.exists(os.path.join(WORK, f"benter_f_{k}.npz")):
            rid, num, p, T = prob(k)
            P_[k], res["T"][k] = as_pred(rid, num, p, t), {a: round(b, 4) for a, b in T.items()}
    for k, x in P_.items():
        q = J.aligned(x, t)
        m = q[1]
        res["損失"][k] = [round(v, 4) for v in boot.ci(J.win_loss(q[0], t))] + [round(float(v), 2) for v in (t.tan[m].mean(), t.fuku[m].mean(), 100 * (t.rk[m] <= 3).mean())]
        print(k, "損失［95%］・単・複・3着内", res["損失"][k])
    for b, c in (("一様", "S"), ("現行", "S"), ("市場", "S"), ("一様", "S0"), ("S", "P"), ("現行", "P"), ("市場", "P")):
        if c in P_:
            v = J.judge(P_[b], P_[c], t, boot, roi=False)
            res["判定"][f"{c} 対 {b}"] = [v.result, [round(x, 4) for x in v.detail.get("損失の差", [])], v.warn, v.reason]
            print(f"{c} 対 {b}:", *res["判定"][f"{c} 対 {b}"])
    with open(os.path.join(HERE, "store", "discovery", "benter_s2.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
