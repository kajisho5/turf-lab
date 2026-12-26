# -*- coding: utf-8 -*-
"""判定器の試験。わざと間違えた候補を正しく裁けるか。
使い方: python backtest/test_benter_judge.py            # 作り物のデータ（自動テスト）
        python backtest/test_benter_judge.py real.npz   # 実データ（段階0の予測と10分前オッズ）でも同じ試験
"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benter_judge as J   # noqa: E402

REAL = sys.argv.pop(1) if len(sys.argv) > 1 and sys.argv[1].endswith(".npz") else None


def norm(p, t):
    st, r = J.seg(t.rid)
    return p / np.add.reduceat(p, st)[r]


def top_of(p, t):
    st, r = J.seg(t.rid)
    k = np.zeros(len(p), int)
    k[np.lexsort((-p, r))[st]] = 1
    return k


def pred(p, t, **k):
    return J.Pred(t.rid, t.num, p, k.pop("top", top_of(p, t)), **k)


def fake(days=300, per=24, seed=1):
    """作り物: 本当の強さ → 市場（ほぼ正しい）と今のモデル（ずれが大きい）。払戻は市場の80%で、現実と同じく大穴ほど割が悪い"""
    g = np.random.default_rng(seed)
    n = g.integers(8, 17, days * per)
    rid = np.repeat(np.arange(len(n)) + 10 ** 6, n)
    st, r = J.seg(rid)
    num = np.arange(len(rid)) - st[r] + 1
    z = g.normal(0, 1.1, len(rid))
    t = J.Truth(rid, num, np.repeat(np.repeat(np.arange(days), per), n), None, None, None, None)
    q = norm(np.exp(z + g.normal(0, .15, len(z))), t)
    order = np.lexsort((-(z + g.gumbel(size=len(z))), r))
    rk = np.empty(len(z), int)
    rk[order] = num
    t.rk, t.q = rk, q
    bias = np.minimum(1, (q / .15) ** .35)
    t.tan = np.where(rk == 1, np.round(80 * bias / q), 0)
    t.fuku = np.where(rk <= 3, np.round(80 * bias / np.minimum(3 * q, .95)), 0)
    return t, norm(np.exp(.8 * z + g.normal(0, .6, len(z))), t)


def real(path):
    D = np.load(path)
    return J.Truth(*[D[k] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q")]), D["base"]


class TestJudge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t, cls.p = real(REAL) if REAL else fake()
        cls.st, cls.r = J.seg(cls.t.rid)
        cls.boot = J.Boot(cls.t.day[cls.st])
        cls.base = pred(cls.p, cls.t, ms=1.0)
        cls.g = np.random.default_rng(9)

    def run_(self, cand, want, base=None):
        v = J.judge(base or self.base, cand, self.t, self.boot)
        print(f"  {self._testMethodName[5:]}: {v.result}（{v.reason}）{v.warn or ''} 差 {[round(x, 4) for x in v.detail.get('損失の差', [])]}")
        self.assertIn(v.result, want if isinstance(want, tuple) else (want,))
        return v

    def test_完全なコピー(self):
        self.run_(pred(self.p.copy(), self.t, ms=1.0), "差なし")

    def test_レース内シャッフル(self):
        self.run_(pred(self.p[np.lexsort((self.g.random(len(self.p)), self.r))], self.t), "不採用")

    def test_二乗の過信(self):
        c = pred(norm(self.p ** 2, self.t), self.t)
        self.assertTrue((c.top == self.base.top).all())
        self.assertIn("対数損失", self.run_(c, "不採用").reason)

    def test_全確率1_1倍(self):
        self.run_(pred(self.p * 1.1, self.t), "無効")

    def test_外れたレースを削除(self):
        lose = np.flatnonzero(np.add.reduceat(np.where(self.base.top > 0, self.t.rk != 1, False).astype(int), self.st) > 0)[:50]
        k = ~np.isin(self.r, lose)
        self.run_(J.Pred(self.t.rid[k], self.t.num[k], self.p[k], self.base.top[k]), "無効")

    def test_レースの重複(self):
        k = np.r_[np.arange(len(self.p)), np.flatnonzero(self.r == 0)]
        self.run_(J.Pred(self.t.rid[k], self.t.num[k], self.p[k], self.base.top[k]), "無効")

    def test_本命だけ低い回収率の馬(self):
        """損失は市場なみに良いが、◎を一番人気の無い馬にする"""
        v = self.run_(pred(self.t.q, self.t, top=top_of(1 / self.t.q, self.t), odds=True), "不採用")
        self.assertIn("回収率", v.reason)

    def test_未来情報(self):
        """着順を混ぜた候補。回収率まで良くなっても採用しない"""
        v = self.run_(pred(norm(self.p * np.exp(1.5 * (self.t.rk == 1)), self.t), self.t), ("人間の判断", "不採用"))
        self.assertTrue(any("混入" in w for w in v.warn))

    def test_正しい改善(self):
        """基準が一様、候補が市場。正確さの検査を通る"""
        n = np.diff(np.r_[self.st, len(self.r)])
        u = 1 / n[self.r]
        v = self.run_(pred(self.t.q, self.t, odds=True), ("採用", "不採用", "人間の判断"), base=pred(u, self.t))
        self.assertLess(v.detail["損失の差"][2], 0)
        self.assertNotIn("対数損失", v.reason)
        self.assertFalse(any("混入" in w for w in v.warn))

    def test_速度(self):
        good = norm(self.t.q ** .999, self.t)
        v = J.judge(pred(self.p, self.t, ms=1.0), pred(good, self.t, ms=2.5, odds=True, top=self.base.top), self.t, self.boot)
        self.assertEqual((v.result, "推論時間" in v.reason), ("人間の判断", True))

    def test_誤って通る割合(self):
        """基準と候補を開催日ごとに無作為に入れ替えた1,000回。良し悪しの無い世界で「良い」と言う割合"""
        a, b = J.win_loss(self.p, self.t), J.win_loss(norm(self.p ** 1.02 * np.exp(self.g.normal(0, .1, len(self.p))), self.t), self.t)
        d, i = b - a, self.boot.i
        x = np.bincount(i, d)
        bad = 0
        for _ in range(1000):
            s = self.g.choice([-1.0, 1.0], len(x))
            bad += np.percentile(self.boot.w @ (x * s) / self.boot.m, 97.5) < 0
        print(f"  誤って通る割合 {bad / 10:.1f}%")
        self.assertLessEqual(bad, 40)


if __name__ == "__main__":
    unittest.main(verbosity=1)
