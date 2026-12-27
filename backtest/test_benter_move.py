# -*- coding: utf-8 -*-
"""オッズの動きを足す計算（benter_move.py）の試験。成績の良し悪しは出さない。
使い方: python backtest/test_benter_move.py 候補名
"""
import os
import sys

import numpy as np

NAME = sys.argv[1]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = ["x"]
import benter_judge as J    # noqa: E402
import benter_move as V     # noqa: E402
import benter_s456 as B     # noqa: E402


def same(x, y, k):
    return np.array_equal(x[k], y[k], equal_nan=True)


def later():
    """買うと決めた後の値（確定オッズ・着順・5分前オッズ）を 2021年から先ででたらめにしても、2021年までの判断が変わらないこと"""
    g = np.random.default_rng(1)
    for now in ("o10", "o5"):
        M = V.market(NAME, now)
        yr = M["day"] // 10000
        T = np.load(os.path.join(V.WORK, "benter_move.npz"))       # 動きは、30分前と決める時の2つのオッズだけから出る
        x = np.log(T["o30"] / (M["o10"] if now == "o10" else T["o5"]))
        c = np.unique(M["rid"], return_inverse=True)[1]
        e = M["d"] - x
        assert np.ptp(e - (np.bincount(c, e) / np.bincount(c))[c]) < 1e-9, "動きに別の時刻のオッズが混ざっている"
        k = yr >= 2021
        X = {a: v.copy() for a, v in M.items()}
        X["ofin"][k] = g.permutation(X["ofin"][k])
        st, r = J.seg(M["rid"])
        o = np.lexsort((g.random(len(r)), r))                  # 着順をレース内で並べ替える
        X["rk"][k] = X["rk"][o][k]
        for a in (None, *V.MOVE):
            for b in (*V.PAY,) if a in (None, "a2") else (None,):      # 比の計算は合成の形によらないので、1つの形で全部見る
                P, Q = V.picks(M, a, b), V.picks(X, a, b)
                assert all(same(P[c], Q[c], (yr >= 2018) & (yr <= 2021)) for c in ("p", "use")), (now, a, b, "先の値を見ている")
                assert not same(P["p"], Q["p"], yr == 2022), "試験になっていない（2021年の着順は2022年の係数に効くはず）"
        k = yr >= 2019
        X = {a: v.copy() for a, v in M.items()}
        X["ofin"][k], X["rk"][k] = g.permutation(X["ofin"][k]), X["rk"][o][k]
        assert V.choose_move(M) == V.choose_move(X), "形を選ぶ時に 2019年以降を見ている"
        for a in (None, V.choose_move(M)[0]):
            assert V.choose_pay(V.picks(M, a, None)) == V.choose_pay(V.picks(X, a, None)), "形を選ぶ時に 2019年以降を見ている"
    print("決めた後の値は使っていない: 合格")


def known():
    """作り物: 動きが勝率を教え、売れた馬ほど配当が下がる世界で、係数と比を取り戻せること"""
    g = np.random.default_rng(3)
    n = g.integers(8, 17, 6 * 6000)
    rid = np.repeat(np.arange(len(n)), n)
    st = np.r_[0, np.cumsum(n)[:-1]]
    f, q, d = g.normal(0, 1, len(rid)), g.normal(0, 1, len(rid)), g.normal(0, 0.2, len(rid))
    z = 0.4 * f + 0.8 * q + 1.5 * d
    win = np.zeros(len(rid), bool)
    e = z + g.gumbel(size=len(rid))
    win[[s + e[s:s + m].argmax() for s, m in zip(st, n)]] = True          # ガンベル分布を足した最大 = softmax の勝率
    M = {"rid": rid, "day": (2016 + rid // 6000 % 7) * 10000 + 101 + rid % 6000 // 40, "rk": np.where(win, 1, 2), "lnf": np.log(B.norm(f, rid)), "lnq": np.log(B.norm(q, rid)), "d": d, "now": 1 / B.norm(q, rid)}
    M["day"] = (2017 + rid // 6000) * 10000 + 101 + rid % 6000 // 40
    M["ofin"] = M["now"] * np.exp(-0.1 - 0.5 * d + g.normal(0, 0.2, len(rid)))
    w = B.S3.Fit(np.column_stack(V.cols(M, "a1")), M["rk"], M["rid"], M["day"]).solve()
    assert np.allclose(w, [0.4, 0.8, 1.5], atol=0.06), w
    M["p"] = B.norm(z, rid)
    ratio, _, W = V.pay(M, "b2")
    k = V.winners(M) & (M["day"] // 10000 >= 2019)
    assert np.allclose(W[2022][:2], [-0.1, -0.5], atol=0.05), W[2022]
    assert abs((M["ofin"][k] / M["now"][k] / ratio[k]).mean() - 1) < 0.01, "平均に戻せていない"
    print("作り物の係数と比を取り戻せる: 合格")


if __name__ == "__main__":
    known()
    later()
