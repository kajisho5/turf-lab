# -*- coding: utf-8 -*-
"""benter_feats4.py の試験。元データは要らない（架空のレースを作って確かめる）。
① ある日の結果と人気を書き換えても、その日までの材料は1つも変わらない ② 見込みとの差を、素直に数え直した答えと比べる ③ late は、続きの開催の結果を入れない
使い方: python backtest/test_benter_feats4.py
"""
import collections
import datetime
import os
import random
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_feats4 as B   # noqa: E402

DAYS = [datetime.date(2015, 1, 3) + datetime.timedelta(days=7 * w + d) for w in range(60) for d in (0, 1)]


def world(seed, spoil=None):
    """架空のレース。spoil の日だけ、着順と人気をでたらめに変える"""
    g, s = random.Random(seed), random.Random(seed + 1)
    out, R = [], []
    for d in DAYS:
        for r in range(1, 9):
            n = g.randint(8, 16)
            k = d.strftime("%Y%m%d").encode() + b"050101" + b"%02d" % r
            fin, pop = g.sample(range(1, n + 1), n), g.sample(range(1, n + 1), n)
            js = g.sample(range(1, 31), n)
            if d == spoil:
                s.shuffle(fin)
                s.shuffle(pop)
            ra = bytearray(b" " * 1000)
            ra[0:3], ra[11:27], ra[705:707] = b"RA7", k, b"24"
            out.append(bytes(ra) + b"\r\n")
            for i in range(n):
                x = bytearray(b" " * 540)
                x[0:3], x[11:27], x[27:28], x[28:30], x[296:301], x[331:332] = b"SE7", k, b"%d" % (i * 8 // n + 1), b"%02d" % (i + 1), b"%05d" % js[i], b"0"
                x[334:336], x[363:365] = b"%02d" % fin[i], b"%02d" % pop[i]
                out.append(bytes(x) + b"\r\n")
                R.append((d, int((k[:10] + k[14:16]).decode()), i + 1, i * 8 // n + 1, n, js[i], fin[i], pop[i]))
    return out, R


def run(lines, D, late=False):
    with tempfile.NamedTemporaryFile(suffix=".txt") as t:
        t.writelines(lines)
        t.flush()
        return B.build(D, t.name, late)


def slow(R, d0, j0, key, days=None):
    """素直な数え直し: 見込みとの差の重みつき合計と回数"""
    want, tot, n = collections.defaultdict(lambda: [0, 0]), 0.0, 0.0
    for d in DAYS:
        if d >= d0:
            break
        rows = [r for r in R if r[0] == d]
        for _, _, u, wk, m, j, fin, pop in rows:
            e = want[pop, B.field(m)]
            if j == j0 and e[0] >= B.ENOUGH and key(u, wk, m, pop):
                w = 0.5 ** ((d0 - d).days / B.HALF) if days is None else float((d0 - d).days <= days)
                tot, n = tot + w * ((fin <= 3) - e[1] / e[0]), n + w
        for _, _, u, wk, m, j, fin, pop in rows:
            e = want[pop, B.field(m)]
            e[0], e[1] = e[0] + 1, e[1] + (fin <= 3)
    return tot, n


def main():
    X = DAYS[80]
    L, R = world(1)
    rid = list(dict.fromkeys(r[1] for r in R))
    n = collections.Counter(r[1] for r in R)
    D = {"rid": np.array(rid), "n": np.array([n[r] for r in rid]), "num": np.array([r[2] for r in R])}
    day = np.array([r[0].toordinal() for r in R])
    a, b = run(L, D), run(world(1, X)[0], D)
    old = day <= X.toordinal()
    assert all(np.array_equal(a[c][old], b[c][old], equal_nan=True) for c in a), "その日の結果が混ざっている"
    assert any(not np.array_equal(a[c][~old], b[c][~old], equal_nan=True) for c in a), "結果が次の日から効いていない"
    g = random.Random(5)
    for i in g.sample([i for i in range(len(R)) if R[i][0] > DAYS[90]], 12):
        d, _, u, wk, m, j, _, _ = R[i]
        t0, n0 = slow(R, d, j, lambda *x: True)
        z = B.zone(wk, u, m)
        t1, n1 = slow(R, d, j, lambda u, w, m, p: B.zone(w, u, m) == z)
        t2, n2 = slow(R, d, j, lambda u, w, m, p: p >= 6)
        for c, v in (("q_a", t0 / (n0 + 50)), ("q_g", t1 / (n1 + 50) - t0 / (n0 + 50)), ("q_l", t2 / (n2 + 50))):
            assert abs(a[c][i] - v) < 1e-6, (c, a[c][i], v)
        hit = [(x[6] <= 3) for x in R if x[5] == j and 0 < (d - x[0]).days <= 30]
        assert abs(np.expm1(a["q_mn"][i]) - len(hit)) < 1e-3
    c = run(L, D, late=True)
    sat = np.array([r[0].weekday() == 5 for r in R])
    assert all(np.array_equal(a[k][sat], c[k][sat], equal_nan=True) for k in a), "土曜は同じはず"
    e = run([x for x in L if x[11:19] != (X - datetime.timedelta(days=0)).strftime("%Y%m%d").encode()], D)
    i = day == X.toordinal() + 1
    assert X.weekday() == 5 and all(np.array_equal(c[k][i], e[k][i], equal_nan=True) for k in a), "late の日曜は、土曜の結果が無い時と同じはず"
    print("合格")


if __name__ == "__main__":
    main()
