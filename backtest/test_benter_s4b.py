# -*- coding: utf-8 -*-
"""勝率の高さで変える較正（benter_s456.py の補正）の試験。作り物のレースで確かめる。
使い方: python backtest/test_benter_s4b.py
"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = ["x"]
import benter_judge as J     # noqa: E402
import benter_s456 as B      # noqa: E402


def world(seed, twist, per=3300):
    """2017〜2022年の作り物。勝ち馬は本当の勝率 π で決まり、手元の p は ln p = twist(ln π) にずれている"""
    g = np.random.default_rng(seed)
    n = g.integers(6, 19, 6 * per)
    rid, st = np.repeat(np.arange(len(n)), n), np.r_[0, np.cumsum(n)[:-1]]
    x = np.exp(g.normal(0, 1.25, len(rid)))
    pi = x / np.add.reduceat(x, st)[rid]
    u, c = g.random(len(n))[rid], np.cumsum(pi)
    c -= (c[st] - pi[st])[rid]
    win = (c >= u) & (c - pi < u)
    win[st[np.add.reduceat(win.astype(int), st) == 0]] = True
    day = (2017 + rid // per) * 10000 + 101 + (rid % per) // 33
    return {"rid": rid, "day": day, "rk": np.where(win, 1, 2)}, B.norm(twist(np.log(pi)), rid), n[rid].astype(float)


def run(seed, twist):
    M, p, n = world(seed, twist)
    f, tab = B.choose(M, p, n)
    lp, yr = np.log(p), M["day"] // 10000
    q, W = B.walk(M, lambda k: np.column_stack(B.FORMS[f](lp[k], np.log(n[k]))), B.ALL[1:], 2017)
    te = yr >= 2019
    st = J.seg(M["rid"][te])[0]
    d = J.Boot(M["day"][te][st]).ci(B.loss(M, q[te], te) - B.loss(M, p[te], te))
    hit = (M["rk"][te] == 1).astype(float)
    return M, p, n, f, tab, d, [sum(a[4] for a in B.deciles(v[te], hit, M["day"][te])) for v in (p, q)]


def main():
    def bend(x):                    # 両端を高く、間を低く見る
        return x + 0.085 * (x + 2.6) ** 2
    M, p, n, f, tab, d, dc = run(1, bend)
    print("ずれた p:", f, "差", np.round(d, 5), "10等分で入った数 前→後", dc)
    assert d[2] < 0 and dc[0] < 8 <= dc[1], "ずれを直せていない"
    M2 = {k: v.copy() for k, v in M.items()}
    late = M2["day"] // 10000 >= 2019
    M2["rk"][late] = np.random.default_rng(5).permutation(M2["rk"][late])
    assert B.choose(M2, p, n) == (f, tab), "選ぶ時に 2019年以降を見ている"
    bad = 0
    for s in range(2, 8):
        *_, d, dc = run(s, lambda x: x)
        print("正しい p:", np.round(d, 5), "10等分", dc)
        bad += d[2] < 0
    assert bad == 0, "正しい p を直してしまう"
    assert B.rising("A", [1.0, 0.0]) and not B.rising("A", [0.2, 0.1])
    print("全部合格")


if __name__ == "__main__":
    main()
