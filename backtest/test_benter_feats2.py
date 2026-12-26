# -*- coding: utf-8 -*-
"""benter_feats2.py の試験: ある日の結果を書き換えても、その日までの材料は1つも変わらない（未来と同じ日の混入の検査）。
使い方: python backtest/test_benter_feats2.py 元データ.txt 馬マスタ.txt s.jsonl.cand.tbl s.jsonl.chokyo.tbl
"""
import os
import random
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_feats2 as B   # noqa: E402
import jra_zst              # noqa: E402

LO, HI, X = b"20180101", b"20191231", b"20190601"


def spoil(x, rng):
    """結果の欄だけをでたらめにする（着順・タイム・通過順・賞金・上がり、レースのラップ）"""
    x = bytearray(x)
    if x[:2] == b"SE":
        if x[334:336] != b"00":
            x[334:336] = b"%02d" % rng.randint(1, 18)
        x[338:342] = b"1%03d" % rng.randint(0, 599)
        x[351:359] = b"".join(b"%02d" % rng.randint(1, 18) for _ in range(4))
        x[365:373], x[390:393] = b"%08d" % rng.randint(0, 10 ** 6), b"%03d" % rng.randint(330, 420)
    elif x[:2] == b"RA":
        x[969:972], x[975:978] = b"%03d" % rng.randint(330, 400), b"%03d" % rng.randint(330, 420)
    return bytes(x)


def main():
    raw, um, cand, chk = sys.argv[1:5]
    with jra_zst.open_bin(raw) as f:
        L = [x for x in f if LO <= x[11:19] <= HI and x[:2] in (b"RA", b"SE")]
    A = np.load(os.path.join(B.WORK, "benter_x.npz"))
    k = (A["day"] >= int(LO)) & (A["day"] <= int(HI))
    kk = np.repeat(k, A["n"])
    D = {"rid": A["rid"][k], "n": A["n"][k], "num": A["num"][kk]}
    day = np.repeat(A["day"][k], D["n"])
    rng = random.Random(1)
    out = []
    for lines in (L, [spoil(x, rng) if x[11:19] == X else x for x in L], [x for x in L if x[11:19] <= X]):
        with tempfile.NamedTemporaryFile(suffix=".txt") as t:
            t.writelines(lines)
            t.flush()
            out.append(B.build(D, t.name, um, cand, chk))
    a, b, c = out
    old, new = day <= int(X), day > int(X)
    bad = [x for x in a if not (np.array_equal(a[x][old], b[x][old], equal_nan=True) and np.array_equal(a[x][old], c[x][old], equal_nan=True))]
    same = [x for x in a if np.array_equal(a[x][new], b[x][new], equal_nan=True)]
    print("その日までの行", int(old.sum()), "後の行", int(new.sum()))
    print("その日までに変わった列（0本が正しい）:", bad)
    print("後の日も変わらない列（結果を使わない列だけのはず）:", same)
    assert not bad
    print("合格")


if __name__ == "__main__":
    main()
