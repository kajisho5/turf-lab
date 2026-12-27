# -*- coding: utf-8 -*-
"""benter_live.py の試験。
使い方: python backtest/test_benter_live.py                                              # 架空の出走表だけ（元データは要らない）
        python backtest/test_benter_live.py 日付 作業フォルダ 前の日までの元データ 出走表 馬マスタ   # 本物で、にせの結果が予想に入らないことを確かめる（10分・成績は見ない）
"""
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_live as L   # noqa: E402


def ra(day, r, kind=b"2"):
    x = bytearray(b"0" * 1270)
    x[0:3], x[11:27], x[705:707], x[697:701], x[873:877] = b"RA" + kind, day + b"050101%02d" % r, b"24", b"1600", b"1000"
    return bytes(x) + b"\r\n"


def se(day, r, u, kind=b"2", fin=0, abn=b"0", made=b"20270108"):
    x = bytearray(b"0" * 553)
    x[0:3], x[3:11], x[11:27], x[28:30], x[30:40] = b"SE" + kind, made, day + b"050101%02d" % r, b"%02d" % u, b"%010d" % (r * 100 + u)
    x[334:336], x[331:332], x[338:342], x[363:365], x[359:363] = b"%02d" % fin, abn, b"1350" if fin else b"0000", b"%02d" % fin, b"0123"
    return bytes(x) + b"\r\n"


def made_up():
    d, old = b"20270109", b"20270103"
    new = [ra(d, 1), ra(d, 2), ra(d, 3), ra(d, 4)] + [se(d, 1, u) for u in range(1, 9)] + [se(d, 2, u, abn=b"1" if u == 3 else b"0") for u in range(1, 9)]
    new += [se(d, 3, u) for u in range(1, 5)] + [se(d, 4, u) for u in range(1, 9)]
    new += [se(d, 1, 5, abn=b"3", made=b"20270109")]                                     # あとから除外になった
    new += [ra(d, 4, b"9")]                                                              # 4Rは中止
    new += [ra(old, 1, b"7")] + [se(old, 1, u, b"7", u) for u in range(1, 9)]            # 確定した成績
    new += [ra(b"20270110", 1, b"7")] + [se(b"20270110", 1, u, b"7", u) for u in range(1, 9)]      # 未来の成績は使わない
    new += [ra(b"20270108", 1)] + [se(b"20270108", 1, u) for u in range(1, 9)]           # 前の日の、まだ確定していないレースも使わない
    hist = [ra(old, 1, b"7")] + [se(old, 1, u, b"7", 9 - u) for u in range(1, 9)] + [ra(b"20261227", 1, b"7")] + [se(b"20261227", 1, u, b"7", u) for u in range(1, 9)]
    with tempfile.TemporaryDirectory() as t:
        a, b, c = (os.path.join(t, x) for x in "abc")
        open(a, "wb").writelines(hist)
        open(b, "wb").writelines(new)
        E, last = L.merge(d, [a], [b], c)
        out = open(c, "rb").read().split(b"\r\n")[:-1]
        assert last == "20270103" and [int(k[14:16]) for k in E] == [1, 2] and [len(v[1]) for v in E.values()] == [7, 7]
        S = [x for x in out if x[:2] == b"SE"]
        assert {x[11:19] for x in S} == {old, b"20261227", d} and all(x[2:3] == b"7" for x in out)
        assert [int(x[334:336]) for x in S if x[11:19] == old] == list(range(1, 9)), "あとから取ったぶんで置き換わっていない"
        today = [x for x in S if x[11:19] == d]
        assert all(x[338:342] == b"0000" and x[359:365] == b"000000" for x in today) and [int(x[28:30]) for x in today] == [1, 2, 3, 4, 6, 7, 8, 1, 2, 4, 5, 6, 7, 8]
        for bad in ([ra(d, 1), *[se(d, 1, 0) for _ in range(1)], *[se(d, 1, u) for u in range(2, 9)]], [ra(b"20270103", 1)]):      # 馬番なし・出走表なし
            open(b, "wb").writelines(bad)
            try:
                L.merge(d, [a], [b], c)
            except L.Stop:
                continue
            raise AssertionError("止まらなかった")
        x = se(d, 1, 3, b"7", 2)
        assert L.blank(x, 5)[334:336] == b"05" and len(L.blank(x, 5)) == len(x)
    print("架空の出走表: 合格")


def real(day, work, hist, new, um):
    import numpy as np
    os.environ["BENTER_END"] = max("2022", day[:4])
    g = random.Random(4)
    perm = {}

    def fake(i, n):
        if n not in perm:
            perm[n] = g.sample(range(1, n + 1), n)
        return perm[n][i]
    out = []
    for f in (None, fake):
        with tempfile.TemporaryDirectory(dir=work) as w:
            out.append(L.rows(day, [hist], new.split(","), [um], w, fake=f))
    (A, a, o, *_), (B, b, p, *_) = out
    bad = [c for c in A if not np.array_equal(A[c], B[c], equal_nan=True)]
    print("馬", len(o), "列", len(A), "にせの着順を変えて変わった列（0本が正しい）", bad)
    assert o == p and not bad and np.array_equal(a, b, equal_nan=True)
    print("本物の出走表: 合格")


if __name__ == "__main__":
    made_up() if len(sys.argv) == 1 else real(*sys.argv[1:])
