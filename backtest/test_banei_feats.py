# -*- coding: utf-8 -*-
"""ばんえいの材料づくり（banei_feats.build）の試験。騎手の1年分の成績を、毎回最初から数える素直な計算と比べる。
2026-12-26: 数え直しをやめて速くした時に作った。作り物のデータだけを使う。
使い方: python3 backtest/test_banei_feats.py"""
import datetime, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import banei_feats as BF

rnd = random.Random(20261226)
races, day = [], datetime.date(2023, 1, 2)
while day < datetime.date(2025, 6, 1):
    for r in range(1, 4):
        jk = rnd.sample(["騎手%d" % i for i in range(14)], 8)
        pos = rnd.sample(range(1, 9), 8)
        done = day < datetime.date(2025, 5, 25)
        races.append(dict(d=day.strftime("%Y%m%d"), r=r, prize=500000, name="", pay={}, h=[
            {"着順": str(pos[i]) if done and rnd.random() > 0.03 else "", "馬番": str(i + 1), "負担重量": "600", "馬名": "馬%d" % rnd.randrange(60),
             "全成績": "1-1-1-5", "騎手成績": "", "齢": "4", "性": "牡", "騎手名": jk[i], "タイム": "15%02d" % rnd.randrange(60), "人気": str(i + 1)}
            for i in range(8)]))
    day += datetime.timedelta(days=rnd.choice([1, 1, 5]))

ng = seen = 0
log = []                                                        # (騎手, 日付, 3着内か)
a3, an = BF.FE.index("jk3"), BF.FE.index("jkn")
for rc, o in zip(races, BF.build(races)):
    fin = [h for h in rc["h"] if h["着順"].isdigit()]
    hs = fin or rc["h"]
    lim = str(int(rc["d"]) - 10000)
    for h, x in zip(hs, o["X"]):
        J = [t for j, d, t in log if j == h["騎手名"] and d >= lim]
        want = sum(J) / len(J) if len(J) >= 20 else None
        got = None if x[a3] != x[a3] else x[a3]
        ng += (got, x[an]) != (want, len(J))
        seen += want is not None
    log += [(h["騎手名"], rc["d"], 1 if int(h["着順"]) <= 3 else 0) for h in fin]
print("ばんえいの材料: %d レース・騎手の成績を比べた頭数 %d・違い %d" % (len(races), seen, ng))
sys.exit(1 if ng or not seen else 0)
