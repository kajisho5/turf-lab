# -*- coding: utf-8 -*-
"""学習に使う年だけを変えたAIを、2026-01-01〜07-12 で1回だけ比べる（参考）。決まりは PREREG_benter_years_20261227.md。
使い方: BENTER_END=2026 python backtest/benter_years.py freeze               # 2年だけ・全部の年 を固める（成績は出さない）
        BENTER_END=2026 python backtest/benter_years.py open 最終試験の行.npz  # 1回だけ比べる（2回目は断る）
"""
import concurrent.futures as cf
import hashlib
import json
import os
import sys

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_chain3 as C3    # noqa: E402
import benter_record as R     # noqa: E402

BF, G, J, S2, lgb, np = C3.BF, C3.G, C3.J, C3.S2, C3.lgb, C3.np
OUT = os.path.join(C3.HERE, "store", "discovery", "benter_years.json")
SPAN = {"2年だけ": ("2024_2025", (20240101, 20250101, 20251231)), "全部の年": ("2013_2025", (20130101, 20250101, 20251231))}
LO, HI = 20260101, 20260712                                   # これより後は読まない


def table():
    G.load()
    X, opt, names = G.matrix(BF.MARK)
    day = np.repeat(S2.table()["day"], G.T["n"])
    assert day.max() >= HI, "表が足りない（BENTER_END=2026 で動かす）"
    assert names == json.load(open(BF.frozen(2022), encoding="utf-8"))["列"], "列の並びが朝のAIと違う"
    return X, opt, names, day


def freeze():
    G.T["now"], G.T["opt"], names, G.T["day"] = table()
    out = {}
    for k, (who, span) in SPAN.items():
        with cf.ProcessPoolExecutor(2, mp_context=G.mp.get_context("fork")) as ex:
            trees = list(ex.map(C3.tree, [(who, s, span) for s in G.SEEDS]))
        u = (G.T["day"] >= span[0]) & (G.T["day"] <= span[2])
        out[k] = {"印": BF.MARK, "名前": who, "期間": span, "学んだレース": int(len(np.unique(G.T["r"][u]))), "木": trees}
        print(k, out[k], flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"固めた": out, "列の数": len(names)}, f, ensure_ascii=False, indent=1)


def score(day, rk, tan, fuku, pop, P, st):
    """P は AI → 全部の馬の勝率。st はレースの始まりの行"""
    n, d = np.diff(np.r_[st, len(rk)]), day[st]
    y = (rk == 1).astype(float)
    loss = {k: -np.add.reduceat(y * np.log(np.maximum(p, 1e-9)), st) / np.add.reduceat(y, st) for k, p in P.items()}
    top = {k: np.array([a + int(np.argmax(p[a:a + m])) for a, m in zip(st, n)]) for k, p in P.items()}
    val = {k: np.column_stack((tan[i], fuku[i], 100.0 * (rk[i] <= 3))) for k, i in top.items()}
    one = np.array([next((a + i for i in range(m) if pop[a + i] == 1), -1) for a, m in zip(st, n)])      # 1番人気に着順が無いレースは外す（最終試験と同じ）
    ok = one >= 0
    fav = np.column_stack((tan[one], fuku[one], 100.0 * (rk[one] <= 3)))
    dif = lambda a, b, lev: [round(v / 1000, 4) for v in R.interval(d, 1000 * (loss[a] - loss[b])[:, None], lev)[0]]      # noqa: E731
    word = lambda v: "良い" if v[2] < 0 else "悪い" if v[1] > 0 else "差は言えない"      # noqa: E731
    main = {f"{a} − {b}": dif(a, b, 97.5) for a, b in (("2年だけ", "朝のAI"), ("2年だけ", "全部の年")) if a in P and b in P}
    ref = [(a, b) for a, b in (("2年だけ", "朝のAI"), ("2年だけ", "全部の年"), ("2年だけ", "いまのAI"), ("全部の年", "朝のAI"), ("全部の年", "いまのAI"), ("朝のAI", "いまのAI")) if a in P and b in P]
    return {"レース": len(st), "開催日": int(len(np.unique(d))), "期間": [int(d.min()), int(d.max())], "1番人気に着順の無いレース": int((~ok).sum()),
            "勝ち馬の読み": {k: round(float(v.mean()), 4) for k, v in loss.items()},
            "主な比べ（97.5%）": {k: {"差": v, "判定": word(v)} for k, v in main.items()},
            "参考: 勝ち馬の読みの差（95%）": {f"{a} − {b}": dif(a, b, 95.0) for a, b in ref},
            "◎［単・複・3着内］（95%）": {**{k: R.interval(d, v) for k, v in val.items()}, "1番人気": R.interval(d[ok], fav[ok])},
            "◎の差［単・複・3着内］（95%）": {**{f"{a} − {b}": R.interval(d, val[a] - val[b]) for a, b in ref}, **{f"{a} − 1番人気": R.interval(d[ok], (val[a] - fav)[ok]) for a in P}},
            "◎が同じ割合": {f"{a} と {b}": round(float((top[a] == top[b]).mean()), 3) for a, b in ref},
            "月ごとの◎［レース・単・複・3着内］": {k: {int(m): [int((d // 100 == m).sum()), *[round(float(x), 1) for x in v[d // 100 == m].mean(0)]] for m in np.unique(d // 100)} for k, v in val.items()}}


def rows(path):
    """最終試験で使った行のうち、2026年だけ。朝のAIといまのAIの勝率もここにある"""
    Z = np.load(path)
    k = (Z["day"] >= LO) & (Z["day"] <= HI)
    return {c: Z[c][k] for c in ("rid", "num", "day", "z", "rk", "pop", "tan", "fuku", "pf", "pold")}


def open_once(path):
    d = json.load(open(OUT, encoding="utf-8"))
    if "結果" in d:
        sys.exit("もう1回比べた。同じ期間でもう一度は試さない（PREREG_benter_years_20261227.md）")
    X, _, _, day = table()
    k = (day >= LO) & (day <= HI)
    rid, num = np.repeat(G.T["rid"], G.T["n"])[k], G.T["num"][k]
    pos = {x: i for i, x in enumerate(zip(rid.tolist(), num.tolist()))}
    A = rows(path)
    X = X[k][[pos[x] for x in zip(A["rid"].tolist(), A["num"].tolist())]]
    st, r = J.seg(A["rid"])

    def predict(files):
        z = 0
        for p, sha in files:
            p = os.path.join(BF.FIN, p)
            assert hashlib.sha256(open(p, "rb").read()).hexdigest() == sha, "固めた木と違う"
            z = z + lgb.Booster(model_file=p).predict(X, num_threads=4) / len(files)
        return z
    old = predict([(f"f_2022_{t['種']}.txt", t["sha256"]) for t in json.load(open(BF.frozen(2022), encoding="utf-8"))["木"]])
    assert np.abs(old - A["z"]).max() < 1e-9, "朝のAIの点数が最終試験と違う"      # 行と材料の対応が正しいことの確かめ
    P = {"2年だけ": None, "全部の年": None, "朝のAI": A["pf"], "いまのAI": A["pold"]}
    for name, m in d["固めた"].items():
        P[name] = S2.softmax(predict([(f"f_{m['名前']}_{t['種']}.txt", t["sha256"]) for t in m["木"]]), st, r)
    d["結果"] = score(A["day"], A["rk"], A["tan"], A["fuku"], A["pop"], P, st)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    np.savez(os.path.join(BF.FIN, "rows_years_2026.npz"), **A, p2=P["2年だけ"], pall=P["全部の年"])
    print(json.dumps(d["結果"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    freeze() if ARGS[0] == "freeze" else open_once(ARGS[1])
