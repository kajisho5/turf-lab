# -*- coding: utf-8 -*-
"""Benter型移行 段階4（較正）・5（着順分布）・6（買い目）。決まりは PREREG_benter_s456_20261227.md。
使い方: python backtest/benter_s456.py 候補名           # benter_s3.py と同じ名前。前の段階が合格した時だけ次へ進む
        python backtest/benter_s456.py 候補名 補正 印   # 勝率の高さで変える較正を足す（決まりは PREREG_benter_s4b_20261227.md）。結果は benter_s456_印.json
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
import benter_s3 as S3     # noqa: E402

WORK = S2.WORK
ALL = (2017, 2018, 2019, 2020, 2021, 2022)
GRID = (1.00, 1.05, 1.10, 1.20)
KNOT = np.log([0.02, 0.15])
# 勝率の高さで変える較正の形。x = ln p、m = ln 頭数 → 特徴の列（係数の少ない順ではなく、決まりに書いた順）
FORMS = {
    "A": lambda x, m: (x, x ** 2),
    "B": lambda x, m: (x, x ** 2, x ** 3),
    "C": lambda x, m: (x, np.maximum(0, x - KNOT[0]), np.maximum(0, x - KNOT[1])),
    "D": lambda x, m: (x, (x + m) ** 2),
}


def norm(z, rid):
    st, r = J.seg(rid)
    return S2.softmax(z, st, r)


def walk(M, make, years, first):
    """年 Y を、first〜(Y−1)年だけで当てた重みで予測する。make(行) → 特徴の列"""
    yr = M["day"] // 10000
    p, W = np.full(len(yr), np.nan), {}
    for Y in years:
        a, b = (yr >= first) & (yr < Y), yr == Y
        x = S3.Fit(make(a), M["rk"][a], M["rid"][a], M["day"][a]).solve()
        W[Y] = [round(float(v), 4) for v in x]
        p[b] = S3.predict(make(b), x, M["rid"][b])
    return p, W


def rising(form, w):
    """p が大きいほど z も大きいか（0.02%〜95%、5〜18頭）"""
    x = np.log(np.geomspace(0.0002, 0.95, 2000))
    return all((np.diff(np.column_stack(FORMS[form](x, np.log(n))) @ w) > 0).all() for n in range(5, 19))


def loss(M, p, k):
    """行 k の、レースごとの −ln p(勝ち馬)。p は k の行だけの配列。同着は平均"""
    F = S3.Fit(np.log(p)[:, None], M["rk"][k], M["rid"][k], M["day"][k])
    return -np.add.reduceat(F.y * np.log(p), F.st)


def choose(M, p, n):
    """2017年と2018年の片方で当て、もう片方で採点して、形を1つ選ぶ。2019年以降は見ない"""
    yr = M["day"] // 10000
    got = {}
    for f, make in FORMS.items():
        L, ok, W = [], True, {}
        for a, b in ((2017, 2018), (2018, 2017)):
            Z = {y: np.column_stack(make(np.log(p[yr == y]), np.log(n[yr == y]))) for y in (a, b)}
            w = S3.Fit(Z[a], M["rk"][yr == a], M["rid"][yr == a], M["day"][yr == a]).solve()
            W[a], ok = [round(float(v), 4) for v in w], ok and rising(f, w)
            L.append(loss(M, S3.predict(Z[b], w, M["rid"][yr == b]), yr == b))
        got[f] = {"損失": float(np.concatenate(L).mean()), "係数": W, "上下が逆にならない": ok, "列": len(W[2017])}
    base = float(np.concatenate([loss(M, p[yr == y], yr == y) for y in (2018, 2017)]).mean())
    ok = [f for f in FORMS if got[f]["上下が逆にならない"]]
    best = min(got[f]["損失"] for f in ok)
    pick = min((f for f in ok if got[f]["損失"] < best + 1e-4), key=lambda f: got[f]["列"])      # 同じ列数なら先に書いた方
    for v in got.values():
        v["補正なしとの差"] = round(v["損失"] - base, 5)
        v["損失"] = round(v["損失"], 5)
    return pick, {"補正なし": round(base, 5), **got, "選んだ形": pick}


def payouts(M):
    """単勝の払戻（100円あたり）。2017〜2018年は本体から、2019年からは採点の表から"""
    tan = np.full(len(M["rid"]), np.nan)
    R = np.load(os.path.join(WORK, "benter_real.npz"))
    k = np.isin(M["rid"], R["rid"])
    tan[k] = R["tan"]
    pos = {(a, b): i for i, (a, b) in enumerate(zip(M["rid"].tolist(), M["num"].tolist()))}
    for rc in S0.races("jra", "20170101", "20181231"):
        if rc["has"]:
            for u, v in zip(rc["n"], rc["tan"]):
                i = pos.get((int(rc["rid"]), int(u)))
                if i is not None:
                    tan[i] = v
    return tan


def deciles(pred, hit, day, seed=J.SEED):
    """小さい順に10等分。[予測の平均, 実績, 下限, 上限, 入ったか]"""
    g = np.empty(len(pred), int)
    g[np.argsort(pred, kind="stable")] = np.arange(len(pred)) * 10 // len(pred)
    d = np.unique(day, return_inverse=True)[1]
    k = d.max() + 1
    w = np.random.default_rng(seed).multinomial(k, np.full(k, 1 / k), J.NBOOT).astype(np.float32)
    out = []
    for j in range(10):
        m = g == j
        q = (w @ np.bincount(d[m], hit[m], k)) / np.maximum(w @ np.bincount(d[m], minlength=k).astype(float), 1e-9)
        lo, hi = np.percentile(q, [2.5, 97.5])
        out.append([round(float(v), 4) for v in (pred[m].mean(), hit[m].mean(), lo, hi)] + [bool(lo <= pred[m].mean() <= hi)])
    return out


def kelly(p, o, ok):
    """同じレースで1頭しか勝たない時の、対数資産を最大にする賭け方（割合）。ok の馬だけを候補にする"""
    f, take, R = np.zeros(len(p)), [], 1.0
    for i in sorted(np.flatnonzero(ok).tolist(), key=lambda i: -p[i] * o[i]):
        if p[i] * o[i] <= R:
            break
        t = take + [i]
        den = 1 - (1 / o[t]).sum()
        if den <= 0:
            break
        take, R = t, (1 - p[t].sum()) / den
    if take:
        f[take] = np.maximum(0, p[take] - R / o[take])
    return f


def drawdown(x):
    x = np.r_[x[0], x]
    return float((np.maximum.accumulate(x) - x).max())


def stage5(M):
    """着順分布。M["p"] は 2017年から入っていること"""
    yr = M["day"] // 10000
    use, te = yr >= 2017, yr >= 2019
    st, r = J.seg(M["rid"])
    n = np.diff(np.r_[st, len(r)])[r]
    s5 = {}
    lam, single = {}, {}
    cnt = {j: np.add.reduceat((M["rk"] == j).astype(int), st) for j in (1, 2, 3)}
    for j in (2, 3):
        clean = np.all([cnt[i] == 1 for i in range(1, j + 1)], axis=0)
        single[j] = clean
        k = use & clean[r] & (M["rk"] >= j)
        S = {a: M[a][k] for a in ("rid", "day")} | {"rk": np.where(M["rk"][k] == j, 1, 9)}
        l_ = np.log(M["p"][k])[:, None]
        q, W = walk(S, lambda m: l_[m], ALL[1:], 2017)
        one = norm(l_[:, 0], S["rid"])
        v = S["day"] // 10000 >= 2019
        s_ = J.seg(S["rid"][v])[0]
        y = S["rk"][v] == 1
        L = [-np.add.reduceat(np.where(y, np.log(a[v]), 0), s_) for a in (q, one)]
        ci = J.Boot(S["day"][v][s_]).ci(L[0] - L[1])
        ok = ci[2] < 0
        lam[j] = {Y: (W[Y][0] if ok else 1.0) for Y in ALL[1:]}
        s5[f"{j}着"] = {"λ": W, "レース": len(s_), "同着で外した": int((~clean & (yr[st] >= 2019)).sum()), "損失 λ=1": round(float(L[1].mean()), 4),
                       "差": [round(a, 5) for a in ci], "判定": "採用" if ok else "λ=1 に固定"}
    top = np.zeros(len(r))
    worst = 0.0
    for i in np.flatnonzero(yr[st] >= 2019):
        v = slice(st[i], st[i] + n[st[i]])
        p, m, Y = M["p"][v], n[st[i]], int(yr[st[i]])
        a, b = p ** lam[2][Y], p ** lam[3][Y]
        P2 = p[:, None] * a[None, :] / (a.sum() - a)[:, None]
        np.fill_diagonal(P2, 0)
        rest = b.sum() - b[:, None] - b[None, :]
        with np.errstate(divide="ignore", invalid="ignore"):
            P3 = (P2 / rest)[:, :, None] * b[None, None, :]
        ix = np.arange(m)
        P3[ix, ix, :] = 0
        P3[ix, :, ix] = 0
        P3[:, ix, ix] = 0
        worst = max(worst, abs(P3.sum() - 1))
        top[v] = p + P2.sum(0) + (P3.sum((0, 1)) if m >= 8 else 0)
    hit = np.where(n >= 8, M["rk"] <= 3, M["rk"] <= 2)[te].astype(float)
    s5["全着順の合計のずれ（最大）"] = float(worst)
    s5["複勝圏の10等分"] = dc = deciles(top[te], hit, M["day"][te])
    s5["完了条件"] = {"2着": s5["2着"]["判定"], "3着": s5["3着"]["判定"], "合計が1": bool(worst < 1e-6), "8つ以上": int(sum(a[4] for a in dc))}
    return s5, worst < 1e-6 and s5["完了条件"]["8つ以上"] >= 8


def stage6(M, t, base, boot, odds=None, first=2017):
    """単勝の買い目。odds は買うかどうかを決めるオッズ（省くと10分前）、first は閾値を選ぶ成績の最初の年"""
    yr = M["day"] // 10000
    te = yr >= 2019
    odds = M["o10"] if odds is None else odds
    T = {k: M[k][te] for k in ("rid", "day", "p")} | {"odds": odds[te]}
    s6 = {}
    tan = payouts(M)
    ev = M["p"] * odds
    pick, table = {}, {}
    for Y in S3.YEARS:
        k = (yr >= first) & (yr < Y) & np.isfinite(tan)
        g = {q: (int((ev[k] >= q).sum()), float(tan[k][ev[k] >= q].mean()) if (ev[k] >= q).any() else 0.0) for q in GRID}
        c = [q for q in GRID if g[q][0] >= 300]
        pick[Y] = max(c, key=lambda q: (g[q][1], -q)) if c else None
        table[Y] = {str(q): [a, round(b, 1)] for q, (a, b) in g.items()}
    s6["閾値の選び方［点数・回収率］"], s6["選んだ閾値"] = table, pick
    thr = np.array([pick.get(int(y)) or np.inf for y in yr])
    buy = te & (ev >= thr)
    s_ = J.seg(T["rid"])[0]
    bn = np.add.reduceat(buy[te].astype(int), s_)
    ret = np.add.reduceat(np.where(buy[te], tan[te], 0), s_)
    d = np.unique(T["day"][s_], return_inverse=True)[1]
    w = boot.w

    def ratio(a, b):
        q = (w @ np.bincount(d, a)) / np.maximum(w @ np.bincount(d, b), 1e-12)
        return [round(float(v), 2) for v in (100 * a.sum() / b.sum(), *(100 * np.percentile(q, [2.5, 97.5])))]
    order = np.argsort(T["day"][s_], kind="stable")
    y6 = T["day"][s_] // 10000
    s6["均等買い"] = {"対象": len(s_), "購入レース": int((bn > 0).sum()), "見送り": int((bn == 0).sum()), "点数": int(bn.sum()), "的中": int((ret > 0).sum()),
                   "回収率": ratio(ret / 100, bn.astype(float)), "最大の落ち込み（100円単位）": round(drawdown(np.cumsum((ret / 100 - bn)[order])), 1),
                   "年ごと［点数・回収率］": {int(Y): [int(bn[y6 == Y].sum()), round(float(ret[y6 == Y].sum() / max(bn[y6 == Y].sum(), 1)), 1)] for Y in S3.YEARS}}
    f = np.zeros(te.sum())
    bt, en = buy[te], np.r_[s_, len(T["p"])]
    for i in np.flatnonzero(bn > 0):
        v = slice(en[i], en[i + 1])
        x = 0.25 * kelly(T["p"][v], T["odds"][v], bt[v])
        f[v] = x * min(1, 0.02 / x.sum()) if x.sum() > 0 else 0
    fs = np.add.reduceat(f, s_)
    day_sum = np.bincount(d, fs)
    f *= np.minimum(1, 0.10 / np.maximum(day_sum, 1e-12))[d[np.repeat(np.arange(len(s_)), np.diff(en))]]
    fs, fr = np.add.reduceat(f, s_), np.add.reduceat(f * tan[te] / 100, s_)
    bank = np.cumprod(1 + np.bincount(d, fr) - np.bincount(d, fs))
    b1 = np.r_[1, bank]
    s6["ケリー"] = {"回収率": ratio(fr, fs), "最後の資金": round(float(bank[-1]), 4), "最大の落ち込み（％）": round(float((1 - b1 / np.maximum.accumulate(b1)).max() * 100), 1),
                 "1日の賭け金の最大（資金比）": round(float(np.bincount(d, fs).max()), 4)}
    base = J.aligned(S2.as_pred(t.rid, t.num, base, t), t)[1]
    fl = ratio(t.tan[base] / 100, np.ones(len(s_)))
    s6["現行◎の単勝"] = fl
    s6["完了条件"] = {"内訳が合う": bool((bn > 0).sum() + (bn == 0).sum() == len(s_)), "購入1,000以上": bool((bn > 0).sum() >= 1000), "現行◎以上": bool(s6["均等買い"]["回収率"][0] >= fl[0])}
    return s6, {"買": buy[te], "点": bn, "払戻": ret}


def main():
    name = ARGS[0]
    res = {"候補": name}
    fix = ARGS[1] == "補正" if len(ARGS) > 1 else False
    out = os.path.join(HERE, "store", "discovery", f"benter_s456{'_' + ARGS[2] if fix else ''}.json")

    def save():
        with open(out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
    M = S3.load(name)
    yr = M["day"] // 10000
    Z = np.column_stack([M["lnf"], M["lnq"]])
    p3, W3 = walk(M, lambda k: Z[k], ALL, 2016)
    M["p"] = p3
    R = np.load(os.path.join(WORK, "benter_real.npz"))
    t = J.Truth(*[R[k] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q")])
    te = yr >= 2019
    assert (M["rid"][te] == t.rid).all() and (M["num"][te] == t.num).all()
    boot = J.Boot(t.day[J.seg(t.rid)[0]])

    def P(p):
        x = S2.as_pred(M["rid"][te], M["num"][te], p[te], t)
        x.odds = True
        return x

    def versus(c, b):
        v = J.judge(P(b), P(c), t, boot, roi=False)
        return [round(x, 5) for x in v.detail["損失の差"]]
    # ---- 段階4
    use = yr >= 2017
    st, r = J.seg(M["rid"])
    n = np.diff(np.r_[st, len(r)])[r]
    F = np.load(os.path.join(WORK, "benter_feats.npz"))["sf"]
    D = S2.table()
    sf = dict(zip(D["rid"].tolist(), F[np.concatenate([[0], np.cumsum(D["n"])[:-1]])].tolist()))
    turf = np.array([sf[x] for x in M["rid"].tolist()]) == 0
    lp = np.where(use, np.log(np.where(use, M["p"], 1)), 0)

    def temp(groups):
        def make(k):
            return np.column_stack([lp[k] * g[k] for g in groups])
        q, W = walk(M, make, ALL[1:], 2017)
        return np.where(yr == 2017, M["p"], q), W
    s4 = res["段階4"] = {}
    pT, wT = temp([np.ones(len(lp), bool)])
    s4["共通の温度（ln p の係数・差）"] = [wT, versus(pT, M["p"])]
    cur, kept = M["p"], []
    for nm, groups in (("K1 頭数別", [n <= 10, (n > 10) & (n < 15), n >= 15]), ("K2 芝・ダート別", [turf, ~turf])):
        lp = np.where(use, np.log(np.where(use, cur, 1)), 0)
        q, W = temp(groups)
        # 2017年は当てる材料が無いので、そのまま
        d = versus(q, cur)
        ok = d[2] < 0
        s4[nm] = {"係数": W, "差": d, "判定": "採用" if ok else "差なし" if d[1] <= 0 else "不採用"}
        if ok:
            cur, kept = np.where(yr == 2017, cur, q), kept + [nm]
    if fix:
        f, s4["補正の選び方（2017〜2018年）"] = choose(M, np.where(use, cur, 1), n)
        lp = np.where(use, np.log(np.where(use, cur, 1)), 0)
        q, W = walk(M, lambda k: np.column_stack(FORMS[f](lp[k], np.log(n[k]))), ALL[1:], 2017)
        q = np.where(yr == 2017, cur, q)
        d = versus(q, cur)
        ok = d[2] < 0 and all(rising(f, w) for w in W.values())
        s4["補正 " + f] = {"係数": W, "差": d, "判定": "採用" if ok else "差なし" if d[1] <= 0 else "不採用"}
        s4["補正なしの10等分"] = deciles(cur[te], (M["rk"][te] == 1).astype(float), M["day"][te])
        if ok:
            cur, kept = q, kept + ["補正 " + f]
    M["p"] = cur
    T = {k: M[k][te] for k in ("rid", "day", "rk", "num", "p", "o10")}
    Fi = S3.Fit(np.log(T["p"])[:, None], T["rk"], T["rid"], T["day"])
    x, B = Fi.boot()
    s4["残した較正"] = kept
    s4["較正の傾き"] = [round(float(v), 4) for v in (x[0], *np.percentile(B[:, 0], [2.5, 97.5]))]
    s4["10等分［予測・実績・下限・上限・入ったか］"] = dc = deciles(T["p"], (T["rk"] == 1).astype(float), T["day"])
    s4["完了条件"] = {"傾き 0.95〜1.05": bool(0.95 <= x[0] <= 1.05), "8つ以上": int(sum(a[4] for a in dc))}
    print(json.dumps(s4, ensure_ascii=False, indent=1), flush=True)
    save()
    if not (s4["完了条件"]["傾き 0.95〜1.05"] and s4["完了条件"]["8つ以上"] >= 8):
        print("段階4 未達。止まる")
        return
    # ---- 段階5
    s5, ok = stage5(M)
    res["段階5"] = s5
    print(json.dumps(s5, ensure_ascii=False, indent=1), flush=True)
    save()
    if not ok:
        print("段階5 未達。止まる")
        return
    # ---- 段階6
    s6, _ = stage6(M, t, R["base"], boot)
    res["段階6"] = s6
    print(json.dumps(s6, ensure_ascii=False, indent=1), flush=True)
    save()

if __name__ == "__main__":
    main()
