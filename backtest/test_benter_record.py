# -*- coding: utf-8 -*-
"""benter_record.py の試験（架空のレースだけ）。使い方: python backtest/test_benter_record.py"""
import datetime
import json
import os
import random
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_record as R   # noqa: E402

T = lambda s: datetime.datetime.fromisoformat(s + "+09:00")      # noqa: E731


def pred(day, posts, g, n=12):
    return {"日": day, "発走": {f"{day}05{i + 1:02d}": p for i, p in enumerate(posts)},
            "レース": {f"{day}05{i + 1:02d}": {"◎": {"朝のAI": g.randint(1, n), "いまのAI": g.randint(1, n), "別のAI": g.randint(1, n)}} for i in range(len(posts))}}


def stops(f, *a):
    try:
        f(*a)
    except R.Broken as e:
        return str(e)
    raise AssertionError("止まらなかった")


def chain(d):
    g, p, q = random.Random(1), os.path.join(d, "r.jsonl"), os.path.join(d, "f.txt")
    a = R.add(p, q, pred("20270109", ["0950", "1020", "1050"], g), T("2027-01-09T07:00"))
    assert len(a["レース"]) == 3 and a["前の指紋"] == "0" * 64
    b = R.add(p, q, pred("20270110", ["0950", "1020", "1050"], g), T("2027-01-10T10:16"))      # 1Rは発走済み、2Rは4分前 → 3Rだけ
    assert list(b["レース"]) == ["202701100503"] and b["間に合わなかったレース"] == ["202701100501", "202701100502"]
    assert "時計が" in stops(R.add, p, q, pred("20270110", ["0950", "1020", "1050"], g), T("2027-01-10T08:00"))
    assert "足せるレースが無い" in stops(R.add, p, q, pred("20270110", ["0950", "1020", "1050"], g), T("2027-01-10T10:17"))
    assert "足せるレースが無い" in stops(R.add, p, q, pred("20270109", ["0950", "1020", "1050"], g), T("2027-01-10T10:18"))      # 2回目は入らない
    assert "日付の違う" in stops(R.add, p, q, {**pred("20270116", ["0950"], g), "日": "20270117"}, T("2027-01-16T07:00"))
    n = len(R.read(p, q)[0])
    good, fp = open(p, encoding="utf-8").read(), open(q, encoding="utf-8").read()
    L = good.splitlines()
    bad = {"中身を1文字": good.replace('"朝のAI": ', '"朝のAI": 1', 1), "行を抜く": "\n".join(L[1:]) + "\n", "順番": "\n".join(L[::-1]) + "\n", "途中で切れる": good[:-5], "後ろを消す": L[0] + "\n"}
    for k, x in bad.items():
        assert x != good
        open(p, "w", encoding="utf-8").write(x)
        stops(R.read, p, q)
    # 記録も指紋も両方作り直しても、公開した指紋（写し）とは合わない
    os.remove(p)
    os.remove(q)
    R.add(p, q, pred("20270109", ["0950", "1020", "1050"], random.Random(9)), T("2027-01-09T07:00"))
    assert open(q).read().splitlines()[0] != fp.splitlines()[0]
    return n


def scoring():
    g = random.Random(3)
    rows, res, want = [], {}, []
    for w in range(140):
        for d in (0, 1):
            day = (datetime.date(2027, 1, 9) + datetime.timedelta(days=7 * w + d)).strftime("%Y%m%d")
            for i in range(30):
                r = f"{day}{i // 12 + 5:02d}{i % 12 + 1:02d}"
                o = g.sample(range(1, 13), 12)
                res[r] = {u: (o.index(u) + 1, False, 500 if o[0] == u else 0, 160 if u in o[:3] else 0, u) for u in range(1, 13)}
                a, b = (o[0] if g.random() < .3 else g.randint(1, 12)), (o[0] if g.random() < .15 else g.randint(1, 12))
                rows.append((r, {"朝のAI": a, "いまのAI": b}))
                if g.random() < .01:
                    f, _, t, k, p = res[r][a]
                    res[r][a] = (99, True, t, k, p)                 # 取消
                elif g.random() < .01:
                    del res[r]
                else:
                    want.append([[res[r][x][2], res[r][x][3], 100.0 * (res[r][x][0] <= 3)] for x in (a, b)])
    day, V, why = R.table(rows, res, R.MAIN)
    assert np.array_equal(V.transpose(1, 0, 2), np.array(want)) and sum(why.values()) == len(rows) - len(want) and len(why) == 2
    v = R.verdict(day, V)
    n = v["1700"]["レース"]
    ud = np.unique(day)
    k = [(day <= d).sum() for d in ud]
    assert n == next(x for x in k if x >= 1700) and v["1700"]["判断"] == "朝のAIの良さが続いている" and "3400" not in v      # 決まったら、その先は判断しない
    assert abs(v["1700"]["差［単・複・3着内］"][0][0] - (V[0] - V[1])[:n, 0].mean()) < .006
    assert R.verdict(day[:900], V[:, :900])["1700"].startswith("まだ")
    s = R.verdict(day, V[[0, 0]])
    assert s["1700"]["判断"] == s["3400"]["判断"] == "まだ言えない"
    assert R.verdict(day, V[::-1])["1700"]["判断"] == "朝のAIのほうが悪い"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        chain(d)
    scoring()
    print("合格")
