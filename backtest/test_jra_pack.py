# -*- coding: utf-8 -*-
"""圧縮（jra_zst.py / jra_pack.py）と、圧縮した表の読み取り（jra_matrix.load_table）の試験。データは全部作り物。
使い方: python backtest/test_jra_pack.py
"""
import io
import json
import os
import random
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jra_matrix as JM   # noqa: E402
import jra_pack as JP     # noqa: E402
import jra_zst as Z       # noqa: E402

rng = random.Random(20261226)
dump = lambda x: json.dumps(x, ensure_ascii=False) + "\n"   # noqa: E731


def fails(fn):
    try:
        fn()
    except Exception:
        return True
    return False


def make(n):
    """作り物のレース n 個 → (本体, cand, chokyo, 時系列) の行"""
    M, C, K, T = [], [], [], []
    num = lambda k=3: rng.choice([None, 0.0, -0.0, round(rng.uniform(-3, 3), k), rng.uniform(-1, 1)])   # noqa: E731
    for i in range(n):
        d = rng.choice(["20141231", "20150114", "20150115", "20200105", "20260214"])
        rid = d + rng.choice(["05", "09", "K6"]) + f"{i % 12 + 1:02d}"
        if any(x[9:21] == rid for x in M):
            continue
        hs = rng.randrange(3, 19)
        rk = list(range(1, hs + 1))
        rng.shuffle(rk)
        if rng.random() < .2:
            rk[0] = None
        if rng.random() < .1:
            rk[1] = rk[2] = 1
        win = [j + 1 for j, x in enumerate(rk) if x == 1]
        pay = rng.choice([{}, {"tan": {}}, {"tan": {str(w): 340 for w in win}, "fuku": {"1": 110}}, {"tan": {str(w): 1230 for w in win}}])
        M.append(dump({"rid": rid, "d": d, "jyo": "架空", "dist": rng.choice([0, 1200, 2400, None]), "pay": pay,
                       "h": [{"n": str(j + 1), "rk": rk[j], **{f: num() for f in JM.F if f not in ("dist", "fn")}, "wt": rng.choice([None, 480]), "wd": rng.randrange(-20, 20)}
                             for j in range(hs)]}))
        for side, cols, p in ((C, JM.CAND, .9), (K, JM.CHK, .6)):
            if rng.random() < p:
                side.append(dump([rid, {str(j + 1): {f: num() for f in rng.sample(cols, len(cols) - rng.randrange(2))} for j in range(hs) if rng.random() < .95}]))
        for t in JM.TAGS if "K" not in rid else ():          # 海外のレースには時系列が無い（本物と同じ）
            for _ in range(rng.choice([1, 1, 1, 2])):
                o = "".join(f"{j + 1:02d}" + (rng.choice(["0000", "----"]) if rng.random() < .01 else f"{rng.randrange(10, 9999):04d}") + f"{j + 1:02d}" if j < hs else " " * 8 for j in range(28))
                T.append((t + " " + "O11" + "0" * 8 + rid[:10] + "0101" + rid[10:]).ljust(47, "0") + o + " " * 332 + "\n")
    rng.shuffle(M)
    return M, C, K, T


def main():
    # 1. 列の圧縮: どんな値でも、元の行に1文字も違わず戻る
    odd = [dump({"rid": f"2020010105{i:02d}", "d": "20200101", "x": v, "h": [{"n": "1", "y": v}, {"n": "2", "z": v}]}) for i, v in enumerate(
        [0, -0.0, 0.0, 1e-9, 1 / 3, 1e300, 2**70, -5, "", "007", "あ\"\\", None, True, [], {"a": [1.5]}, 0.1 + 0.2, 1.25, 99999999999])]
    odd.append(dump({"d": "20200101", "rid": "202001010599", "後から": 1, "h": []}))
    for L in ([], odd[:1], odd):
        assert list(JP.Table(JP.pack_lines(L)).lines()) == L
    M, C, K, T = make(300)
    for L in (M, C, K):
        assert list(JP.Table(JP.pack_lines(L)).lines()) == L
    # 2. 表: 素直な実装・今までの実装・圧縮した表の3つが同じ
    seen = set()
    for n in (0, 1, 2, 30, 400):
        a = make(n)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "束.txt")
            with open(p, "w", encoding="utf-8") as f:
                for t, x in zip("MCKT", a):
                    f.writelines(t + y for y in x)
            r = JM.load_ref(p)
            t = JM.load_table(JM.open_tables(p))
            assert JM.digest(r) == JM.digest(t) == JM.digest(JM.load_fast(p, 1)), n
            assert r["X"].dtype == t["X"].dtype and np.array_equal(r["why"], t["why"])
            seen |= {i for i, c in enumerate(r["why"]) if c} | ({"使えたレース"} if len(r["n"]) else set())
    assert seen >= {0, 1, 2, 4, "使えたレース"}, f"試験のデータが甘い: {seen}"
    # 3. 壊れた .tbl は読まない
    b = JP.pack_lines(M)
    for i in (0, 9, 20, 60, len(b) // 2, len(b) - 1):
        assert fails(lambda: list(JP.Table(b[:i] + bytes([b[i] ^ 1]) + b[i + 1:]).lines())), i
    assert fails(lambda: JP.Table(b[:-5]))
    # 4. .zst: 元が無くても同じに読める。切れたもの・壊れたものは例外になる
    with tempfile.TemporaryDirectory() as d:
        for size in (0, 1, Z.BLOCK - 1, Z.BLOCK, Z.BLOCK + 1, 3_000_000):
            p = os.path.join(d, f"{size}.txt")
            raw = (rng.randbytes(5000) + b"\n") * (size // 5001 + 1)
            raw = raw[:size]
            with open(p, "wb") as f:
                f.write(raw)
            Z.pack_zst(p)
            os.remove(p)
            assert Z.exists(p)
            with Z.open_bin(p) as f:
                assert f.read() == raw
            with Z.open_bin(p) as f:
                assert list(f) == list(io.BytesIO(raw))
        with open(p + ".zst", "rb") as f:
            z = f.read()
        for bad in (z[:-16], z[:-1], z[:len(z) // 2] + z[-16:], z[:len(z) // 2] + bytes([z[len(z) // 2] ^ 1]) + z[len(z) // 2 + 1:]):
            with open(p + ".zst", "wb") as f:
                f.write(bad)
            assert fails(lambda: Z.open_bin(p).read())
    print("合格")


if __name__ == "__main__":
    main()
