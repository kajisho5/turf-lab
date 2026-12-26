# -*- coding: utf-8 -*-
"""中央: 3つの考え方の天井を測る。決まりは PREREG_jra_ceiling_20261226.md。出すのは集計だけ。2023年以降は読まない。
使い方: python backtest/ceil_jra.py 本体.tbl cand.tbl chokyo.tbl 時系列 元データ.txt[:...]
"""
import json
import os
import sys

import lightgbm as lgb
import numpy as np
from scipy.optimize import minimize

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jra_matrix as JM   # noqa: E402
import jra_pack as JP     # noqa: E402
import jra_zst as Z       # noqa: E402
import build_jra_dataset as BD   # noqa: E402

END = 20221231


def place_odds(ts, rids, t):
    """時系列の行 → [レース, 馬番] の複勝オッズの下限（0 = 無い）"""
    ix = {r: i for i, r in enumerate(rids.tolist())}
    od = np.zeros((len(rids), 100))
    for x in ts.split(b"\n"):
        if x[:3] != t:
            continue
        r = x[4:]
        i = ix.get(int(r[11:21] + r[25:27])) if (r[11:21] + r[25:27]).isdigit() else None
        if i is None:
            continue
        for p in range(267, 603, 12):
            n, lo = r[p:p + 2], r[p + 2:p + 6]
            if n.isdigit() and lo.isdigit():
                od[i, int(n)] = int(lo) / 10
    return od


def corners(paths, rids):
    """実際の4コーナーの位置 [レース, 馬番]（0 = 無い）"""
    ix = {str(r).encode(): i for i, r in enumerate(rids.tolist())}
    c4 = np.zeros((len(rids), 100))
    for p in paths:
        with Z.open_bin(p) as f:
            for x in f:
                if x[:2] != b"SE":
                    continue
                k = x[BD.S_KEY]
                i = ix.get(k[:10] + k[14:16])
                if i is not None:
                    c4[i, BD.num(x[BD.S_UMA]) or 0] = BD.num(x[BD.S_C4]) or 0
    return c4


def roi(m, pay):
    return (float(pay[m].mean()), int(m.sum())) if m.any() else (float("nan"), 0)


def band3(pop):
    return np.where(pop < 3, 0, np.where(pop < 6, 1, 2))


def main():
    M = JM.load(sys.argv[1:5])
    keep = M["rid"] // 10000 <= END
    n = M["n"]
    race0 = np.repeat(np.arange(len(n)), n)
    h = keep[race0]
    n, rid = n[keep], M["rid"][keep]
    st = np.concatenate([[0], np.cumsum(n)[:-1]])
    race = np.repeat(np.arange(len(n)), n)
    X, num, rk, odds, win = M["X"][h], M["num"][h].astype(int), M["rk"][h], M["odds"][h], np.nan_to_num(M["pay"][h])
    print(f"{len(n):,}レース {len(num):,}頭 {rid.min() // 10000}〜{rid.max() // 10000}")
    with Z.open_bin(sys.argv[4]) as f:
        ts = f.read()
    # 払戻（複勝・馬連・ワイド）
    T = JP.Table(sys.argv[1])
    row = {r: i for i, r in enumerate(T["R.rid"].items())}
    P = T["R.pay"]
    at = np.full(len(P.m), -1)
    at[P.m == JP.HAS] = P.w
    fuku, pair = np.zeros((len(n), 100)), {"umaren": np.zeros((len(n), 19, 19)), "wide": np.zeros((len(n), 19, 19))}
    for i, r in enumerate(rid.tolist()):
        d = json.loads(P.aux[at[row[str(r)]]])
        for k, y in (d.get("fuku") or {}).items():
            fuku[i, int(k)] = y
        for g in pair:
            for k, y in (d.get(g) or {}).items():
                a, b = sorted(map(int, k.split("-")))
                if b < 19:
                    pair[g][i, a, b] = y
    fuk = fuku[race, num]
    order = np.lexsort((num, odds[:, 1], race))
    pop = np.empty(len(num), int)
    pop[order] = np.arange(len(num)) - st[race]
    res = {}

    # ---- C
    print("\n[C] 単勝と複勝の食い違い")
    k = np.where(n >= 8, 3, 2)
    N = n.max()
    pad = np.full((len(n), N), -1)
    pos = np.arange(len(num)) - st[race]
    pad[race, pos] = np.arange(len(num))
    mask = pad >= 0

    def lp(o):
        z = np.full((len(n), N), -np.inf)
        z[race, pos] = -np.log(o)
        return z

    def soft(z):
        z = z - z.max(-1, keepdims=True)
        e = np.exp(z)
        return e / e.sum(-1, keepdims=True)
    top = np.full((len(n), 3), -1)
    for j in (1, 2, 3):
        w = np.flatnonzero(rk == j)
        top[race[w], j - 1] = pos[w]
    clean = (top >= 0).all(1)                                   # 同着の無いレースだけで当てはめる

    def nll(v, z):
        t = 0
        idx = np.flatnonzero(clean)
        zz = z[idx].copy()
        for j in range(3):
            t -= np.log(np.clip(soft(np.where(np.isinf(zz), -np.inf, v[j] * np.where(np.isinf(zz), 0, zz)))[np.arange(len(idx)), top[idx, j]], 1e-12, 1)).mean()
            zz[np.arange(len(idx)), top[idx, j]] = -np.inf
        return t

    def p3(v, z):
        f = np.where(mask, z, 0)
        A = [np.where(mask, np.exp(v[j] * (f - f.max(1, keepdims=True))), 0) for j in range(3)]
        P1 = A[0] / A[0].sum(1, keepdims=True)
        out = P1.copy()
        S1, S2 = A[1].sum(1), A[2].sum(1)
        for i in range(N):                                      # 1着 i
            q2 = np.where(mask, A[1], 0) / np.maximum(S1 - A[1][:, i], 1e-300)[:, None] * P1[:, i][:, None]
            q2[:, i] = 0
            out += q2
            for j in range(N):                                  # 2着 j
                if i == j:
                    continue
                q3 = A[2] / np.maximum(S2 - A[2][:, i] - A[2][:, j], 1e-300)[:, None] * q2[:, j][:, None]
                q3[:, i] = q3[:, j] = 0
                out += np.where((k == 3)[:, None], q3, 0)
        return out[race, pos]
    for nm, j, t in (("10分前", 1, b"T10"), ("確定＝天井", 4, b"FIN")):
        o = np.where(np.isnan(odds[:, j]), odds[:, 1], odds[:, j])
        z = lp(o)
        v = minimize(nll, [1, .85, .75], args=(z,), method="Nelder-Mead", options={"xatol": 1e-3, "fatol": 1e-6}).x
        ev = p3(v, z) * place_odds(ts, rid, t)[race, num]
        print(f"  {nm}: 係数 {np.round(v, 3)}  確率の合計の平均 {np.bincount(race, p3(v, z)).mean():.2f}")
        for c in (1.0, 1.05, 1.1, 1.2):
            r = roi(ev >= c, fuk)
            s = np.sort(fuk[ev >= c])[::-1]
            res[f"C {nm} {c}"] = [round(r[0], 1), r[1]]
            print(f"    見込み≥{c}: {r[1]:,}点 {r[0]:.1f}%  的中 {(fuk[ev >= c] > 0).mean() * 100 if r[1] else 0:.0f}%  上位30本抜き {s[30:].sum() / max(r[1], 1):.1f}%", flush=True)

        # 追加: 確率のくせを直してから（偶数年と奇数年で互いに採点）
        po, p0, nr = place_odds(ts, rid, t)[race, num], p3(v, z), n[race]
        odd = (rid[race] // 10**8) % 2 == 1
        F, hit, q = np.column_stack([np.log(p0), np.log(np.maximum(po, 1)), nr]), (fuk > 0).astype(float), np.zeros(len(p0))
        for side in (odd, ~odd):
            b = lgb.train({"objective": "binary", "learning_rate": .05, "num_leaves": 7, "min_data_in_leaf": 1000, "verbose": -1, "num_threads": 2,
                           "monotone_constraints": [1, -1, 0], "seed": 1, "deterministic": True, "force_row_wise": True}, lgb.Dataset(F[~side], hit[~side]), 300)
            q[side] = b.predict(F[side])
        ev = q * po
        for c in (.9, .95, 1.0, 1.05, 1.1):
            m = ev >= c
            x = np.sort(fuk[m])[::-1]
            res[f"C2 {nm} {c}"] = [round(roi(m, fuk)[0], 1), int(m.sum())]
            print(f"    くせを直した見込み≥{c}: {m.sum():,}点 {roi(m, fuk)[0]:.1f}%  的中 {hit[m].mean() * 100 if m.any() else 0:.0f}%  上位30本抜き {x[30:].sum() / max(m.sum(), 1):.1f}%", flush=True)

    # ---- B
    print("\n[B] 買われていないことを情報にする")
    lq = -np.log(odds[:, 1])
    lq -= np.repeat(np.log(np.add.reduceat(1 / odds[:, 1], st)), n)
    yr = rid[race] // 10**8
    pred = np.zeros(len(lq))
    for y in np.unique(yr):
        b = lgb.train({"objective": "regression", "learning_rate": .05, "num_leaves": 63, "min_data_in_leaf": 200, "feature_fraction": .8, "verbose": -1,
                       "num_threads": 2, "seed": 1, "deterministic": True, "force_row_wise": True}, lgb.Dataset(X[yr != y], lq[yr != y]), 400)
        pred[yr == y] = b.predict(X[yr == y])
    dif = lq - pred
    dif -= np.repeat(np.add.reduceat(dif, st) / n, n)
    print(f"  公開の材料だけで人気の {1 - (lq - pred).var() / lq.var():.0%} を説明")
    ob = np.digitize(odds[:, 1], [5, 10, 20, 50], right=True)

    def best(d, pay):
        q = np.digitize(d, np.quantile(d, np.arange(.1, 1, .1)))
        key = ob * 10 + q
        c, s = np.bincount(key, minlength=50), np.bincount(key, pay, 50)
        r = np.where(c >= 1000, s / np.maximum(c, 1), 0)
        return r, c
    rng = np.random.default_rng(1)
    for nm, pay in (("単勝", win), ("複勝", fuk)):
        r, c = best(dif, pay)
        i = int(r.argmax())
        fk = []
        for _ in range(20):
            o2 = np.lexsort((rng.random(len(dif)), race))
            fk.append(best(dif[o2], pay)[0].max())
        res[f"B {nm}"] = [round(float(r[i]), 1), int(c[i]), round(float(max(fk)), 1)]
        print(f"  {nm}: 最高の区分 {r[i]:.1f}%（オッズ帯{i // 10}・ずれ{i % 10}・{c[i]:,}点）  偽物20回の最高 {max(fk):.1f}% 平均 {np.mean(fk):.1f}%")
        q = np.digitize(dif, np.quantile(dif, np.arange(.1, 1, .1)))
        print("    ずれ10等分（左=買われていない）:", " ".join(f"{pay[q == j].mean():.1f}" for j in range(10)))

    def ll(v, *c):
        z = sum(a * b for a, b in zip(v, c))
        e = np.exp(z - np.maximum.reduceat(z, st)[race])
        p = e / np.add.reduceat(e, st)[race]
        w = rk == 1
        return -np.log(np.clip(np.bincount(race[w], p[w], len(n)), 1e-12, 1)).mean()
    a = minimize(ll, [1], args=(lq,), method="Nelder-Mead").fun
    b = minimize(ll, [1, 0, 0], args=(lq, dif, dif * dif), method="Nelder-Mead", options={"maxiter": 600})
    print(f"  勝ち馬の読み: オッズだけ {a:.5f} → ＋ずれ {b.fun:.5f}（差 {b.fun - a:+.5f}・係数 {np.round(b.x, 3)}）")

    # ---- A
    print("\n[A] 一緒に来る馬")
    c4 = corners(sys.argv[5].split(":"), rid)[race, num] / n[race]
    f = X[:, JM.COLS.index("fpf")]
    sty = {"予想": np.where(np.isnan(f), 3, np.where(f <= .33, 0, np.where(f > .66, 2, 1))),
           "実際＝天井": np.where(c4 == 0, 3, np.where(c4 <= .33, 0, np.where(c4 > .66, 2, 1)))}
    bd = band3(pop)
    I, J = [], []
    for s, m in zip(st, n):
        a, b = np.triu_indices(m, 1)
        I.append(s + a)
        J.append(s + b)
    I, J = np.concatenate(I), np.concatenate(J)
    lo, hi = np.minimum(num[I], num[J]), np.maximum(num[I], num[J])
    bb = np.minimum(bd[I], bd[J]) * 3 + np.maximum(bd[I], bd[J])
    nmS, nmB = "前中後", ["1-3", "4-6", "7-"]
    for g, single in (("umaren", win), ("wide", fuk)):
        py = pair[g][race[I], lo, hi]
        base = {b: py[bb == b].mean() for b in np.unique(bb)}
        for nm, s in sty.items():
            e1 = np.array([[single[(bd == b) & (s == q)].mean() / single[bd == b].mean() for q in range(3)] for b in range(3)])
            out = []
            ss = np.minimum(s[I], s[J]) * 4 + np.maximum(s[I], s[J])
            for b in base:
                b1, b2 = b // 3, b % 3
                for q in (0, 1, 2, 5, 6, 10):
                    q1, q2 = q // 4, q % 4
                    m = (bb == b) & (ss == q)
                    c = int(m.sum())
                    if c < 1000:
                        continue
                    if b1 == b2 or q1 == q2:
                        exp = (e1[b1, q1] * e1[b2, q2] + e1[b1, q2] * e1[b2, q1]) / 2
                    else:                                       # 人気と脚質の組み合わせ方ごとの割合で平均
                        w = ((bd[I[m]] == b1) == (s[I[m]] == q1)).mean()
                        exp = w * e1[b1, q1] * e1[b2, q2] + (1 - w) * e1[b1, q2] * e1[b2, q1]
                    real = py[m].mean()
                    lift = real / base[b] / exp
                    out.append((base[b] * lift, real, lift, c, f"{nmB[b1]}×{nmB[b2]} {nmS[q1]}{nmS[q2]}", base[b]))
            out.sort(reverse=True)
            res[f"A {g} {nm}"] = [[round(float(x), 2) for x in t[:3]] + [t[3], t[4]] for t in out[:3]]
            print(f"  {g} 脚質={nm}: 区分 {len(out)}")
            for t in out[:4]:
                print(f"    {t[4]}: 相性だけの回収率 {t[0]:.1f}%（元 {t[5]:.1f}% × 相性 {t[2]:.2f}）  そのまま買うと {t[1]:.1f}%  {t[3]:,}点")
            ff = [t for t in out if t[4].endswith("前前")]
            print("    前前:", " / ".join(f"{t[4][:-3]} 相性{t[2]:.2f}" for t in ff), flush=True)
    # 追加: 流れを前もって予想する
    w3 = (rk <= 3) & (c4 > 0)
    y = np.bincount(race[w3], c4[w3], len(n)) / np.maximum(np.bincount(race[w3], minlength=len(n)), 1)
    g = lambda v, fn: np.array([fn(a[~np.isnan(a)]) if (~np.isnan(a)).any() else np.nan for a in np.split(v, st[1:])])   # noqa: E731
    lpf = X[:, JM.COLS.index("lpf")]
    pr = 1 / odds[:, 1]
    R = np.column_stack([n, X[st, JM.COLS.index("dist")], g(f, np.mean), g(f, np.min), g(f, lambda a: (a <= .2).sum()), g(f, lambda a: (a <= .33).mean()), g(f, lambda a: (a > .66).mean()),
                         g(lpf, np.mean), g(lpf, lambda a: (a <= .15).sum()), np.bincount(race, np.nan_to_num(f, nan=.5) * pr, len(n)) / np.bincount(race, pr, len(n)),
                         (rid // 100) % 100])
    yy = rid // 10**8
    ok = y > 0
    pp = np.zeros(len(n))
    for v in np.unique(yy):
        b = lgb.train({"objective": "regression", "learning_rate": .03, "num_leaves": 15, "min_data_in_leaf": 200, "verbose": -1, "num_threads": 2, "seed": 1,
                       "deterministic": True, "force_row_wise": True}, lgb.Dataset(R[(yy != v) & ok], y[(yy != v) & ok]), 200)
        pp[yy == v] = b.predict(R[yy == v])
    print(f"\n[A 追加] 流れの予想と実際の相関 {np.corrcoef(pp[ok], y[ok])[0, 1]:.3f}")
    s = sty["予想"]
    six = (pop[I] < 6) & (pop[J] < 6)
    for nm, m0, q in (("後ろ有利の上位2割で 後×後", pp >= np.quantile(pp, .8), 2), ("前有利の上位2割で 前×前", pp <= np.quantile(pp, .2), 0)):
        for g_ in ("umaren", "wide"):
            py = pair[g_][race[I], lo, hi]
            a, b, c = m0[race[I]] & six & (s[I] == q) & (s[J] == q), m0[race[I]] & six, six
            res[f"A2 {nm} {g_}"] = [round(float(py[a].mean()), 1), int(a.sum())]
            print(f"  {nm} {g_}: {py[a].mean():.1f}%（{a.sum():,}点）  同じレースの6番人気以内の全組 {py[b].mean():.1f}%  全レース {py[c].mean():.1f}%")
    os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "store", "discovery"), exist_ok=True)
    json.dump(res, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "store", "discovery", "jra_ceiling.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
