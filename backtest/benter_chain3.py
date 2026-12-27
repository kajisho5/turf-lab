# -*- coding: utf-8 -*-
"""PREREG_benter_s2d_20261227.md の進行役。
使い方: python backtest/benter_chain3.py select     # 騎手の材料3つを、2016〜2018年で1つずつ判定（途中で止めても続きから）
        python backtest/benter_chain3.py look       # 残ったモデルを2019〜2022年で見る（参考。合否には使わない）
        python backtest/benter_chain3.py freeze J   # 騎手を足したAIを、朝のAIと同じ年・同じ手順で固める
        BENTER_END=2026 python backtest/benter_chain3.py freeze A|B   # 学習の年を変えたAIを固める
"""
import concurrent.futures as cf
import hashlib
import json
import os
import sys

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_final as BF   # noqa: E402
import benter_items as BI   # noqa: E402

G, J, S2, lgb, np = BF.G, BF.J, BF.S2, BF.lgb, BF.np
OUT = os.path.join(HERE, "store", "discovery", "benter_s2d.json")
HEAD, TAIL = BF.MARK.split("@", 1)
SPAN = {"A": (20250101, 20260101, 20260712), "B": (20130101, 20260101, 20260712)}      # 学ぶ初日・本数を決める期間の初日・最後の日


def load():
    return json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}


def save(d):
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def select():
    F, now, log = G.Field(G.SEL), BF.MARK, []
    for k in ("Q1", "Q2", "Q3"):
        c = now.split("@")[0] + "+" + k + "@" + TAIL
        r = G.keep(F.row(c, now), BI.EVERY[k][0])
        ok = r["判定"] in ("採用", "人間の判断") and r["差"][2] < 0
        log.append({"何を": BI.EVERY[k][0], "試した": [r], "残した": r["印"] if ok else None})
        now = r["印"] if ok else now
    d = load()
    d["騎手の材料"], d["騎手を足したAI"] = log, now if now != BF.MARK else None
    save(d)
    print("騎手を足したAI", d["騎手を足したAI"])


def look():
    d = load()
    if d["騎手を足したAI"]:
        d["参考: 2019〜2022年"] = G.Field(G.CONF).row(d["騎手を足したAI"], BF.MARK)
        save(d)
        print(d["参考: 2019〜2022年"])


def tree(a):
    """学ぶ期間と、本数を決める期間を日付で切る。手順は benter_final.tree と同じ"""
    who, s, (lo, mid, hi) = a
    X, o, r, rk, day = G.T["now"], G.T["opt"], G.T["r"], G.T["rk"], G.T["day"]
    P = {**S2.P, "num_leaves": o["lv"], "feature_fraction": o["ff"]}
    assert not o["hl"] and o["lo"] == "S"                       # 朝のAIの設定: 古い年を軽くしない・1着を当てる

    def data(k, ref=None):
        sk, rr = J.seg(r[k])
        return lgb.Dataset(X[k], np.zeros(k.sum()), reference=ref, params=P, free_raw_data=False).construct(), S2.objective(sk, rr, rk[k], np.ones(k.sum()), 1)
    a, b = (day >= lo) & (day < mid), (day >= mid) & (day <= hi)
    d, f = data(a)
    v = data(b, d)[0]
    sb, rb = J.seg(r[b])
    m = lgb.train({**P, "seed": s, "objective": f}, d, 600, valid_sets=[v], feval=lambda z, _: ("loss", S2.loss(S2.softmax(z, sb, rb), rk[b], sb), False),
                  callbacks=[lgb.early_stopping(50, verbose=False)])
    it = m.best_iteration
    d, f = data(a | b)
    m = lgb.train({**P, "seed": s, "objective": f}, d, it)
    path = os.path.join(BF.FIN, f"f_{who}_{s}.txt")
    m.save_model(path)
    return {"種": s, "本数": it, "sha256": hashlib.sha256(open(path, "rb").read()).hexdigest()}


def freeze(who):
    d = load()
    mark = d["騎手を足したAI"] if who == "J" else BF.MARK
    G.load()
    G.T["now"], G.T["opt"], names = G.matrix(mark)
    G.T["day"] = np.repeat(S2.table()["day"], G.T["n"])
    span = (20130101, 20220101, 20221231) if who == "J" else SPAN[who]
    assert G.T["day"].max() >= span[2] or who == "J", "表が足りない（BENTER_END=2026 で動かす）"
    with cf.ProcessPoolExecutor(2, mp_context=G.mp.get_context("fork")) as ex:
        trees = list(ex.map(tree, [(who, s, span) for s in G.SEEDS]))
    k = (G.T["day"] >= span[0]) & (G.T["day"] <= span[2])
    d.setdefault("固めた", {})[who] = {"印": mark, "期間": span, "学んだレース": int(len(np.unique(G.T["r"][k]))), "木": trees, "列": names}
    save(d)
    print(who, {a: b for a, b in d["固めた"][who].items() if a != "列"}, len(names))


if __name__ == "__main__":
    {"select": select, "look": look}[ARGS[0]]() if ARGS[0] != "freeze" else freeze(ARGS[1])
