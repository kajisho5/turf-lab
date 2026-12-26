# -*- coding: utf-8 -*-
"""PREREG_benter_s2c_20261227.md の進行役。途中で止めても、終わったところは飛ばして続きから進む。
使い方: python backtest/benter_chain2.py select    # 選ぶ年で、材料と学習の設定を1つずつ決める
        python backtest/benter_chain2.py confirm   # 確かめ（2019〜2022年・1回）と、段階3に渡す予測の書き出し
"""
import json
import os
import sys

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = ["x", "none"]
import numpy as np          # noqa: E402

import benter_grid as G     # noqa: E402
import benter_items as BI   # noqa: E402
import benter_judge as J    # noqa: E402
import benter_s2 as S2      # noqa: E402

BASE = "S+G1+G2+G3"
OUT = os.path.join(HERE, "store", "discovery", "benter_s2c.json")
MORNING = ["H", "J", "T", "R", "K", "A", "C", "P", "O", "M"]
SETTINGS = [("直前の年も足す", ["re=1"]), ("古い年の軽くし方", ["hl=1.5", "hl=6", "hl=0"]), ("使う年数", ["yr=3", "yr=5", "yr=7", "yr=20"]),
            ("木の形", ["lv=15", "lv=63", "ff=0.5"]), ("3着まで当てる", ["lo=P"])]


def add(name, kind):
    a = name.split("@")
    return "@".join([a[0] + "+" + kind] + a[1:])


def save(d):
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def select():
    F, X = G.Field(G.SEL), G.Field((2019, 2020))
    now, log = BASE, []

    def tryit(cands, why, field=F):
        nonlocal now
        R = [G.keep(field.row(c, now), why) for c in cands]
        ok = [r for r in R if r["判定"] in ("採用", "人間の判断") and r["差"][2] < 0]
        log.append({"何を": why, "試した": R, "残した": min(ok, key=lambda r: r["損失"])["印"] if ok else None})
        if ok:
            now = log[-1]["残した"]
        save({"経過": log, "いま": now})
    for k in MORNING:
        tryit([add(now, k)], BI.KIND[k][0])
    tryit([add(now, "X")], BI.KIND["X"][0], X)
    full = "S+" + "+".join(k for k, v in BI.KIND.items() if v[1] == BI.MORNING and k not in BI.S)
    if G.key(full) != G.key(now):
        tryit([full], "全部入り（朝）")
    for why, ops in SETTINGS:
        tryit([now + "@" + o for o in ops], why)
    morning = now
    for k in ("V", "W"):
        tryit([add(now, k)], BI.KIND[k][0])
    save({"経過": log, "いま": now, "朝用": morning, "10分前用": now})
    print("朝用", morning, "／10分前用", now)


def export(name, tag, shuffle=False):
    """段階2・3のプログラムが読む形で、2016〜2022年の予測を書き出す"""
    G.load()
    D = G.predict(name, G.CONF if shuffle else G.SEL + G.CONF, shuffle)
    k = np.isin(G.T["ry"], G.CONF if shuffle else G.SEL + G.CONF)
    yr = G.T["ry"][k]
    assert np.array_equal(D["num"], G.T["num"][k])
    np.savez(os.path.join(G.WORK, f"benter_f_{tag}.npz"), rid=D["rid"], num=D["num"], rk=G.T["rk"][k], year=yr, z=D["z"])


def confirm():
    d = json.load(open(OUT, encoding="utf-8"))
    F = G.Field(G.CONF)
    t = F.t
    P = {"一様": F.pred("=一様"), "市場": F.pred("=市場"), "現行": S2.as_pred(t.rid, t.num, np.load(os.path.join(G.WORK, "benter_real.npz"))["base"], t)}

    def get(name, tag, shuffle=False):
        export(name, tag, shuffle)
        rid, num, p, T = S2.prob(tag)
        P[tag] = S2.as_pred(rid, num, p, t)
        return T

    def cmp(c, b):
        v = J.judge(P[b], P[c], t, F.boot)
        m = J.aligned(P[c], t)[1]
        r = {"損失": round(v.detail["損失 候補"], 4), "差": [round(x, 4) for x in v.detail["損失の差"]], "単複3着内": [round(float(x), 2) for x in
             (t.tan[m].mean(), t.fuku[m].mean(), 100 * (t.rk[m] <= 3).mean())], "単の差": [round(x, 2) for x in v.detail["単の差"]], "複の差": [round(x, 2) for x in v.detail["複の差"]],
             "警告": [w for w in v.warn if "速度" not in w]}
        yr = t.day[J.seg(t.rid)[0]] // 10000
        e = J.win_loss(J.aligned(P[c], t)[0], t) - J.win_loss(J.aligned(P[b], t)[0], t)
        r["年ごとの差"] = {int(y): round(float(e[yr == y].mean()), 4) for y in np.unique(yr)}
        res[f"{c} 対 {b}"] = r
        print(f"{c} 対 {b}", r, flush=True)
        return r["差"][2] < 0
    res = {}
    get(BASE, "前回")
    get(d["朝用"], "朝用")
    ok = cmp("朝用", "前回")
    use = "朝用" if ok else None
    if d["10分前用"] != d["朝用"]:
        get(d["10分前用"], "10分前用")
        a, b = cmp("10分前用", "前回"), cmp("10分前用", "朝用")
        if a and b:
            use = "10分前用"
    if use:
        name = d[use]
        G_shuffle = get(name, "並べ替え", True)
        for b in ("一様", "現行", "市場"):
            cmp(use, b)
        cmp("並べ替え", "一様")
        r = res
        done = r[f"{use} 対 一様"]["差"][2] < 0 and r[f"{use} 対 現行"]["差"][2] < 0 and r["並べ替え 対 一様"]["差"][2] >= 0 and not r[f"{use} 対 市場"]["警告"]
    d["いま"] = d["10分前用"]
    d["確かめ"] = res
    d["段階3に使う"] = use
    d["段階2"] = "合格" if use and done else "未達"
    save(d)
    print("段階3に使う", use, d.get(use), "段階2", d["段階2"])


if __name__ == "__main__":
    {"select": select, "confirm": confirm}[ARGS[0]]()
