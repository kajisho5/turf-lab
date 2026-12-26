# -*- coding: utf-8 -*-
"""Benter型移行 段階2: S（benter_s2.py）に芝・ダートの5列だけを足した候補 SD。元データなしで bt_jra.jsonl だけから作る。決まりは PREREG_benter_sd_20261227.md。
使い方: python backtest/benter_link.py             # 前走をつなぐ（最初に1回）
        python backtest/benter_sd.py check        # 材料の値の確かめ（成績は見ない）
        python backtest/benter_sd.py train SD     # 学習と予測（SD0＝着順を並べ替えた対照）
        python backtest/benter_sd.py score SD     # 採点
"""
import json
import os
import sys

import numpy as np

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = ["x"]
import benter_judge as J   # noqa: E402
import benter_s0 as S0     # noqa: E402
import benter_s2 as S2     # noqa: E402

WORK = S2.WORK
COLS = {"SD": ["surf", "psurf", "schg", "sn", "sct3"]}
LEAK_LINE = 1.961                                             # 記録にある10分前オッズ 1.981 − 0.02
BASE = S2.table


def surface():
    """芝・ダートの5列。その馬の「走る前」の姿だけを使う"""
    L = np.load(os.path.join(WORK, "benter_link.npz"))
    surf, prev, top3, cn = L["surf"].astype(int), L["prev"], (L["rk"] >= 1) & (L["rk"] <= 3), L["cn"]
    n = len(surf)
    run, hit = np.zeros((n, 3), np.int32), np.zeros((n, 3), np.int32)
    known = np.zeros(n, bool)
    for i, (j, c) in enumerate(zip(prev.tolist(), cn.tolist())):
        if c == 0:
            known[i] = True
        elif j >= 0 and known[j]:                             # j は必ず i より前の日
            known[i] = True
            run[i], hit[i] = run[j], hit[j]
            run[i, surf[j]] += 1
            hit[i, surf[j]] += top3[j]
    ix = np.arange(n)
    ps = np.where(prev >= 0, surf[prev], np.nan)
    sn = np.where(known, run[ix, surf], np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        s3 = np.where(sn > 0, hit[ix, surf] / sn, np.nan)
    X = np.column_stack([surf, ps, np.where(np.isnan(ps), np.nan, ps != surf), sn, s3]).astype(np.float32)
    return L, X, known, run


def table():
    D = BASE()
    L, X, _, _ = surface()
    k = np.flatnonzero(L["rid"] // 10 ** 8 >= 2005)
    rid = np.repeat(D["rid"], D["n"])
    assert len(k) == len(rid) and (L["rid"][k] == rid).all() and (L["num"][k] == D["num"]).all(), "行の並びが合わない"
    return {f: D[f] for f in ("n", "rk", "day", "rid", "num")} | {"X": np.hstack([D["X"], X[k]])}


def check():
    L, X, known, run = surface()
    y = L["rid"] // 10 ** 8
    v = y >= 2005
    print(f"2005年〜: 通算がたどれた {100 * known[v].mean():.2f}%  路面別の合計＝通算の出走数 {100 * (run.sum(1) == L['cn'])[known].mean():.3f}%")
    for j, c in enumerate(COLS["SD"]):
        x = X[v, j]
        print(f"  {c}: 値がある {100 * np.isfinite(x).mean():.1f}%  平均 {np.nanmean(x):.3f}  最小 {np.nanmin(x):.2f}  最大 {np.nanmax(x):.2f}")


def truth():
    """採点の表。10分前オッズがあれば benter_real.npz、無ければ段階0の予測から平地だけ"""
    p = os.path.join(WORK, "benter_real.npz")
    if os.path.exists(p):
        D = np.load(p)
        return J.Truth(*[D[k] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q")]), D["base"], True
    D = np.load(os.path.join(WORK, "benter_s0_jra.npz"))
    with open(os.path.join(HERE, "store", "discovery", "benter_s0_jra.json"), encoding="utf-8") as f:
        T = json.load(f)["T"]
    L = np.load(os.path.join(WORK, "benter_link.npz"))
    st = np.flatnonzero(np.r_[True, L["rid"][1:] != L["rid"][:-1]])
    flat = set(L["rid"][st][L["surf"][st] < 2].tolist())
    out, i = [], 0
    for rid, day, m, has in zip(D["rid"].astype(np.int64), D["day"], D["n"], D["has"]):
        v = slice(i, i + m)
        i += m
        if day // 10000 < 2019 or not has or int(rid) not in flat or not (D["rk"][v] == 1).any():
            continue
        z = D["score"][v] / T[str(day // 10000)]
        e = np.exp(z - z.max())
        o = np.argsort(D["num"][v])
        out.append(np.column_stack([np.full(m, rid), D["num"][v], np.full(m, day), D["rk"][v], D["tan"][v], D["fuku"][v], e / e.sum()])[o])
    out.sort(key=lambda a: a[0, 0])
    A = np.vstack(out)
    rid, num, day, rk = (A[:, k].astype(np.int64) for k in range(4))
    return J.Truth(rid, num, day, rk, A[:, 4], A[:, 5], None), A[:, 6], False


def score(names):
    t, base, real = truth()
    st, r = J.seg(t.rid)
    boot = J.Boot(t.day[st])
    n = np.diff(np.r_[st, len(r)])
    if t.q is None:
        t.q = 1 / n[r]                                        # 判定器の「市場との差」は使わない（LEAK_LINE で見る）
    P = {"一様": S2.as_pred(t.rid, t.num, 1 / n[r], t), "現行": S2.as_pred(t.rid, t.num, base, t)}
    if real:
        P["市場"] = S2.as_pred(t.rid, t.num, t.q, t)
    res = {"レース": len(st), "10分前オッズのあるレースだけ": real, "T": {}, "損失・単・複・3着内": {}, "判定": {}, "年ごとの損失": {}}
    for k in ["S"] + names + [x + "0" for x in names]:
        if os.path.exists(os.path.join(WORK, f"benter_f_{k}.npz")):
            rid, num, p, T = S2.prob(k)
            P[k], res["T"][k] = S2.as_pred(rid, num, p, t), {a: round(b, 4) for a, b in T.items()}
    yr = t.day[st] // 10000
    for k, x in P.items():
        a = J.aligned(x, t)
        assert not isinstance(a, str), a
        ls = J.win_loss(a[0], t)
        m = a[1]
        res["損失・単・複・3着内"][k] = [round(v, 4) for v in boot.ci(ls)] + [round(float(v), 2) for v in (t.tan[m].mean(), t.fuku[m].mean(), 100 * (t.rk[m] <= 3).mean())]
        res["年ごとの損失"][k] = [round(float(ls[yr == y].mean()), 4) for y in range(2019, 2023)]
        print(k, res["損失・単・複・3着内"][k], res["年ごとの損失"][k])
        if k in names and ls.mean() <= LEAK_LINE:
            print("  ★未来情報の疑い: 損失が良すぎる")
            res["判定"][k + " 混入"] = "疑いあり"
    pairs = [("一様", "S"), ("現行", "S")] + [(b, c) for c in names for b in ("S", "現行", "一様", "市場")] + [("一様", c + "0") for c in names]
    for b, c in pairs:
        if b in P and c in P:
            v = J.judge(P[b], P[c], t, boot, roi=False)
            verdict = {"採用": "良い", "人間の判断": "良い"}.get(v.result, v.result)
            res["判定"][f"{c} 対 {b}"] = [verdict, [round(x, 4) for x in v.detail["損失の差"]]]
            print(f"{c} 対 {b}:", *res["判定"][f"{c} 対 {b}"])
    with open(os.path.join(HERE, "store", "discovery", "benter_sd.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


def train(name):
    S2.table = table
    S2.train(name, shuffle=name.endswith("0"))


if __name__ == "__main__":
    {"check": lambda: check(), "train": lambda: train(ARGS[1]), "score": lambda: score(ARGS[1:])}[ARGS[0]]()
