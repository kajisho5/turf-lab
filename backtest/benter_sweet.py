# -*- coding: utf-8 -*-
"""「想定オッズの1.5倍以上・10倍未満」の単勝買いを中央で1回だけ計算する（参考）。決まりは PREREG_benter_sweet_20261228.md。
使い方: python backtest/benter_sweet.py dry  最終試験の行.npz    # 着順と払戻をレースの中で入れ替えた偽物で、動くことだけを確かめる
        python backtest/benter_sweet.py open 最終試験の行.npz    # 1回だけ計算する（2回目は断る）
"""
import hashlib
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_judge as J    # noqa: E402

OUT = os.path.join(HERE, "store", "discovery", "benter_sweet.json")
LAST, TIMES, CAP, KEEP, FEW = 20260712, 1.5, 10.0, 0.8, 300      # KEEP = 単勝の払戻率
AI = {"朝のAI": "pf", "オッズ込みのAI": "p", "いまのAI": "pold"}


def load(path):
    Z = np.load(path)
    A = {c: Z[c] for c in ("rid", "num", "day", "sf", "o10", "ofin", "rk", "pop", "tan", "pf", "p", "pold", "pq", "full")}
    assert A["day"].max() <= LAST
    k = A["full"] & (A["sf"] < 2)
    return {c: v[k] for c, v in A.items()}


def fake(A):
    """レースの中で、着順と払戻の組を馬の間で入れ替える"""
    g = np.random.default_rng(1)
    o, i = np.lexsort((g.random(len(A["rid"])), A["rid"])), np.arange(len(A["rid"]))
    assert (A["rid"][o] == A["rid"][i]).all()
    return A | {"rk": A["rk"][o], "tan": A["tan"][o]}


def run(A):
    st, r = J.seg(A["rid"])
    yr = A["day"] // 10000
    boot = J.Boot(A["day"][st])
    di = boot.i[r]                                         # 馬 → 開催日
    nd = boot.w.shape[1]
    win = A["tan"] > 0

    def draws(b):
        return 100 * (boot.w @ np.bincount(di[b], A["tan"][b] / 100, nd)) / np.maximum(boot.w @ np.bincount(di[b], minlength=nd).astype(float), 1e-9)

    def roi(b, lev=95.0):
        if not b.any():
            return None
        t = (100 - lev) / 2
        return [round(float(v), 1) for v in (A["tan"][b].mean(), *np.percentile(draws(b), [t, 100 - t]))]

    def gap(a, b, lev=95.0):
        if not a.any():
            return None
        t = (100 - lev) / 2
        return [round(float(v), 1) for v in (A["tan"][a].mean() - A["tan"][b].mean(), *np.percentile(draws(a) - draws(b), [t, 100 - t]))]

    def buy(b, p=None, lev=95.0):
        n = int(b.sum())
        x = {"点数": n, "買ったレース": int(len(np.unique(r[b]))), "的中": int(win[b].sum()), "的中率": round(float(100 * win[b].mean()), 1) if n else None, "回収率": roi(b, lev)}
        if not n:
            return x
        x["大きい払戻5本を除く"] = round(float((A["tan"][b].sum() - np.sort(A["tan"][b])[-5:].sum()) / n), 1)
        x["年ごと［点数・的中・回収率］"] = {int(y): [int((b & (yr == y)).sum()), int((b & (yr == y) & win).sum()), round(float(A["tan"][b & (yr == y)].mean()), 1) if (b & (yr == y)).any() else None] for y in np.unique(yr)}
        x["10分前オッズの中央値"] = round(float(np.median(A["o10"][b])), 1)
        if p is not None:
            x["勝率［AIの見込み・オッズだけの見込み・実際］"] = [round(float(100 * v), 1) for v in (p[b].mean(), A["pq"][b].mean(), (A["rk"][b] == 1).mean())]
            f = b & (A["ofin"] > 0)
            x["10分前→確定の配当［買った馬・当たった馬］（中央値）"] = [round(float(np.median(A["ofin"][u] / A["o10"][u])), 3) if u.any() else None for u in (f, f & win)]
        return x

    top = {k: np.zeros(len(r), bool) for k in AI}
    for k, c in AI.items():
        top[k][np.lexsort((A["num"], -A[c], r))[st]] = True
    low = A["o10"] < CAP
    fav = A["pop"] == 1
    R = {"対象レース": len(st), "頭数": len(r), "期間": [int(A["day"].min()), int(A["day"].max())], "開催日": nd,
         "比べる相手": {**{f"◎を全部（{k}）": buy(v, A[AI[k]]) for k, v in top.items()}, "1番人気を全部": buy(fav), "10倍未満を全部": buy(low)}}
    for k, c in AI.items():
        p, main = A[c], k != "いまのAI"
        ev, evf = p * A["o10"], p * A["ofin"]
        b = (ev >= TIMES) & low
        x = {"主な買い方": buy(b, p, 97.5 if main else 95.0), "回収率の範囲": 97.5 if main else 95.0, "◎を全部との差": gap(b, top[k]), "10倍未満を全部との差": gap(b, low)}
        v = x["主な買い方"]["回収率"]
        x["答え"] = "少なすぎて言えない" if b.sum() < FEW else "もうかると言える" if v[1] > 100 else "買えば減る" if v[2] < 100 else "どちらとも言えない"
        x["参考: 10倍未満に絞らない"] = buy(ev >= TIMES, p)
        x["参考: 絞った時 − 絞らない時"] = gap(b, ev >= TIMES)
        x["参考: 想定オッズ＝0.8÷勝率"] = buy((ev >= TIMES * KEEP) & low, p)
        x["参考: 想定オッズ＝0.8÷勝率・絞らない"] = buy(ev >= TIMES * KEEP, p)
        x["参考: ◎が当てはまる時だけ"] = buy(b & top[k], p)
        x["参考: 確定オッズで選ぶ（実際には買えない）"] = buy((evf >= TIMES) & (A["ofin"] < CAP) & (A["ofin"] > 0), p)
        R[k] = x
    ev = A["pf"] * A["o10"]
    e = (0, 1, 1.25, 1.5, 2, np.inf)
    R["参考: 朝のAI・10倍未満を 勝率×オッズ で分ける"] = {f"{a}〜{b}": buy(low & (ev >= a) & (ev < b), A["pf"]) for a, b in zip(e, e[1:])}
    return R


if __name__ == "__main__":
    how, path = sys.argv[1:3]
    A = load(path)
    if how == "dry":
        R = run(fake(A))
        print("動いた。対象", R["対象レース"], "レース。偽物の 10倍未満を全部:", R["比べる相手"]["10倍未満を全部"]["回収率"])
    elif how == "open":
        if os.path.exists(OUT):
            sys.exit("もう1回計算した。同じ期間でもう一度は試さない（PREREG_benter_sweet_20261228.md）")
        R = {"使った行の sha256": hashlib.sha256(open(path, "rb").read()).hexdigest()} | run(A)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        print(json.dumps(R, ensure_ascii=False, indent=1))
