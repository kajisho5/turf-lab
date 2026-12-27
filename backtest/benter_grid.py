# -*- coding: utf-8 -*-
"""材料の入・切と、学習の設定を選んで、基礎モデル f を学習・採点する。材料の一覧は benter_items.py、決まりは PREREG_benter_s2c_20261227.md。
使い方: python backtest/benter_grid.py list                          # 種類と項目の一覧
        python backtest/benter_grid.py plan out|in|all [印] [-- 種類…]   # 何通りか・何分かかるかを出すだけ
        python backtest/benter_grid.py run  out|in|all [印] [-- 種類…]   # 1つ抜き・1つ足し・指定した種類の全部の組み合わせ
        python backtest/benter_grid.py one  印…                       # 1つだけ試す
        python backtest/benter_grid.py show                          # これまでの結果の表
        python backtest/benter_grid.py doc                           # 設計図の一覧を書き直す
印の書き方: S+G1+G2+G3 ＝ 種類を足す（S は、いまのAIと同じ31列）。S+G1-B2 ＝ 種類を抜く。S+G1-fpf ＝ 項目を1つ抜く。S+h_s ＝ 項目を1つ足す。
  学習の設定は @ の後ろ: @hl=6（重みが半分になる年数。0で減らさない）@yr=5（使う年数）@re=1（直前の年も足して学習し直す）@lv=15（葉）@ff=0.5（列の割合）@lo=P（3着まで当てる）
終わった組み合わせは nardata/grid/ に残り、次からは飛ばす。途中で止めても、続きから始まる。
採点は「選ぶ年」（2016〜2018年）。2019〜2022年は、最後の確かめにだけ使う（confirm）。2023年以降は、材料の表に入っていない。
"""
import concurrent.futures as cf
import hashlib
import itertools
import json
import multiprocessing as mp
import os
import re
import sys
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import lightgbm as lgb
import numpy as np

ARGS = sys.argv[1:]
sys.argv = ["x", "none"]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_items as BI   # noqa: E402
import benter_judge as J    # noqa: E402
import benter_s2 as S2      # noqa: E402

WORK = S2.WORK
OUT = os.path.join(WORK, "grid")
LOG = os.path.join(HERE, "store", "discovery", "benter_grid.json")
SEL, CONF = (2016, 2017, 2018), (2019, 2020, 2021, 2022)
SEEDS, JOBS = (1, 2, 3), 2
DEF = {"hl": 3.0, "yr": 10, "re": 0, "lv": 31, "ff": 0.8, "lo": "S"}
T = {}


# ---- 印
def parse(name):
    """印 → (種類の集まり, 足す項目, 抜く項目, 設定)"""
    head, *opts = name.split("@")
    kinds, plus, minus = set(), set(), set()
    for sg, w in re.findall(r"([+-]?)([A-Za-z_0-9]+)", head):
        ks = BI.S if w == "S" else [w] if w in BI.EVERY else None
        if ks is None and w not in BI.ALL:
            sys.exit(f"知らない種類・項目: {w}")
        if ks and sg == "-":
            kinds -= set(ks)
        elif ks:
            kinds |= set(ks)
        else:
            (minus if sg == "-" else plus).add(w)
    o = dict(DEF)
    for x in opts:
        k, v = x.split("=")
        o[k] = type(DEF[k])(v)
    return kinds, plus, minus, o


def key(name):
    """同じ中身の印を、1通りの書き方にそろえる"""
    kinds, plus, minus, o = parse(name)
    a = (["S"] if set(BI.S) <= kinds else [k for k in BI.S if k in kinds]) + [k for k in BI.EVERY if k in kinds and k not in BI.S]
    plus, minus = {c for c in plus if BI.ALL[c] not in kinds}, {c for c in minus if BI.ALL[c] in kinds}
    s = "+".join(a + [c for c in BI.ALL if c in plus]) + "".join("-" + c for c in BI.ALL if c in minus)
    return s + "".join(f"@{k}={o[k]:g}" if k != "lo" else f"@{k}={o[k]}" for k in DEF if o[k] != DEF[k])


# ---- 学習
def load():
    if T:
        return
    D = S2.table()
    from benter_s0 import F31
    n = D["n"]
    T.update(n=n, rk=D["rk"], rid=D["rid"], num=D["num"], X=D["X"], F31=F31, ry=np.repeat(D["day"] // 10000, n))
    T["st"], T["r"] = J.seg(np.repeat(np.arange(len(n)), n))
    T["f"], T["g"] = (np.load(os.path.join(WORK, p)) for p in ("benter_feats.npz", "benter_feats2.npz"))
    p = os.path.join(WORK, "benter_feats3.npz")                       # 参考に測る列（無くてもよい）
    T["f3"] = np.load(p) if os.path.exists(p) else {}
    p = os.path.join(WORK, "benter_feats4.npz")                       # 騎手の材料（PREREG_benter_s2d_20261227.md）
    T["f4"] = np.load(p) if os.path.exists(p) else {}
    T["memo"] = {}


def column(src, c):
    if c not in T["memo"]:
        T["memo"][c] = T["X"][:, T["F31"].index(c)] if src == "x" else T[src][c]
    return T["memo"][c]


def matrix(name):
    k, p, m, o = parse(name)
    C = BI.cols(k, p, m)
    C = sorted((x for x in C if x[0] == "x"), key=lambda x: T["F31"].index(x[1])) + [x for x in C if x[0] != "x"]     # 31列の並びは本番と同じ
    return np.column_stack([column(s, c) for s, c in C]), o, [c for _, c in C]


def fit(a):
    """年 Y を予測する木を、種 s で1つ学習する。benter_s2.py の train と同じ計算（印に設定が無い時）"""
    Y, s, shuffle = a
    X, o, ry, r = T["now"], T["opt"], T["ry"], T["r"]
    rk = T["rk0"] if shuffle else T["rk"]
    P = {**S2.P, "num_leaves": o["lv"], "feature_fraction": o["ff"]}
    a, b, c = (ry >= Y - 1 - o["yr"]) & (ry <= Y - 2), ry == Y - 1, ry == Y

    def data(k):
        sk, rr = J.seg(r[k])
        w = 0.5 ** ((ry[k].max() + 1 - ry[k]) / o["hl"]) if o["hl"] else np.ones(k.sum())
        return lgb.Dataset(X[k], np.zeros(k.sum()), params=P, free_raw_data=False).construct(), S2.objective(sk, rr, rk[k], w, 3 if o["lo"] == "P" else 1)
    d, f = data(a)
    sb, rb = J.seg(r[b])
    v = lgb.Dataset(X[b], np.zeros(b.sum()), reference=d, params=P, free_raw_data=False).construct()
    m = lgb.train({**P, "seed": s, "objective": f}, d, 600, valid_sets=[v], feval=lambda z, _: ("loss", S2.loss(S2.softmax(z, sb, rb), rk[b], sb), False),
                  callbacks=[lgb.early_stopping(50, verbose=False)])
    it = m.best_iteration
    if o["re"]:                                                       # 直前の年も足して、同じ本数で学習し直す
        d, f = data((ry >= Y - o["yr"]) & (ry <= Y - 1))
        m = lgb.train({**P, "seed": s, "objective": f}, d, it)
    return m.predict(X[c], num_iteration=it, raw_score=True), it, m.feature_importance("gain", iteration=it)


def predict(name, years, shuffle=False):
    """その印の、年ごとの点数。無い年だけ学習する"""
    name = key(name)
    d = os.path.join(OUT, hashlib.sha1((name + ("|shuffle" if shuffle else "")).encode()).hexdigest()[:16])
    os.makedirs(d, exist_ok=True)
    todo = [Y for Y in years if not os.path.exists(os.path.join(d, f"{Y}.npz"))]
    if todo:
        load()
        if shuffle and "rk0" not in T:
            g = np.random.default_rng(77)
            T["rk0"] = T["rk"][np.lexsort((g.random(len(T["rk"])), T["r"]))]
        t0 = time.time()
        T["now"], T["opt"], names = matrix(name)
        seeds = (1,) if shuffle else SEEDS
        jobs = [(Y, s, shuffle) for Y in todo for s in seeds]
        with cf.ProcessPoolExecutor(JOBS, mp_context=mp.get_context("fork")) as ex:
            res = dict(zip(jobs, ex.map(fit, jobs)))
        sec = (time.time() - t0) / len(jobs)
        for Y in todo:
            R = [res[Y, s, shuffle] for s in seeds]
            z = np.zeros(len(R[0][0]))
            for x, _, _ in R:
                z += x / len(seeds)
            k = T["ry"] == Y
            tmp = os.path.join(d, f"{Y}.tmp.npz")
            np.savez(tmp, z=z, rid=np.repeat(T["rid"], T["n"])[k], num=T["num"][k], it=[x[1] for x in R], gain=np.mean([x[2] for x in R], 0), sec=sec, name=name, cols=names)
            os.replace(tmp, os.path.join(d, f"{Y}.npz"))
    D = [np.load(os.path.join(d, f"{Y}.npz")) for Y in years]
    return {k: np.concatenate([x[k] for x in D]) for k in ("rid", "num", "z")} | {"it": [x["it"].tolist() for x in D], "gain": np.mean([x["gain"] / x["gain"].sum() for x in D], 0),
                                                                                "sec": float(np.mean([x["sec"] for x in D]))}


# ---- 採点
def truth(years):
    """平地・10分前と確定のオッズがそろい、勝ち馬のいるレース。2016〜2018年は初回だけ払戻を付けて残す"""
    if years[0] >= 2019:
        D = np.load(os.path.join(WORK, "benter_real.npz"))
        k = np.isin(D["day"] // 10000, years)
        return J.Truth(*[D[c][k] for c in ("rid", "num", "day", "rk", "tan", "fuku", "q")])
    path = os.path.join(WORK, "benter_sel.npz")
    if not os.path.exists(path):
        import benter_s0 as S0
        M = np.load(os.path.join(WORK, "benter_mkt.npz"))
        k = M["day"] // 10000 <= 2018
        A = {c: M[c][k] for c in ("rid", "num", "day", "rk", "o10")}
        pay = {(int(r["rid"]), int(u)): (a, b) for r in S0.races("jra", "20160101", "20181231") if r["has"] for u, a, b in zip(r["n"], r["tan"], r["fuku"])}
        P = np.array([pay.get(x, (np.nan, np.nan)) for x in zip(A["rid"].tolist(), A["num"].tolist())], float)
        st, r = J.seg(A["rid"])
        ok = (np.add.reduceat(np.isnan(P[:, 0]).astype(int), st) == 0)[r]
        q = 1 / A["o10"]
        q /= np.add.reduceat(q, st)[r]
        np.savez(path, tan=P[ok, 0], fuku=P[ok, 1], q=q[ok], **{c: A[c][ok] for c in ("rid", "num", "day", "rk")})
        print("払戻が無くて外したレース", int((~ok[st]).sum()), flush=True)
    D = np.load(path)
    k = np.isin(D["day"] // 10000, years)
    return J.Truth(*[D[c][k] for c in ("rid", "num", "day", "rk", "tan", "fuku", "q")])


class Field:
    """採点の場。温度は1のまま使う（学習が確率を直接当てているので、2016年より前の予測が無くても測れる）"""
    def __init__(self, years):
        self.years, self.t = years, truth(years)
        self.boot = J.Boot(self.t.day[J.seg(self.t.rid)[0]])
        self.memo = {}

    def pred(self, name, shuffle=False):
        k = (name if name.startswith("=") else key(name), shuffle)
        if k not in self.memo:
            t = self.t
            if name == "=一様":
                st, r = J.seg(t.rid)
                p = S2.as_pred(t.rid, t.num, 1 / np.diff(np.r_[st, len(r)])[r], t)
            elif name == "=市場":
                p = S2.as_pred(t.rid, t.num, t.q, t)
            else:
                D = predict(name, self.years, shuffle)
                o = np.lexsort((D["num"], D["rid"]))
                rid = D["rid"][o]
                st, r = J.seg(rid)
                p = S2.as_pred(rid, D["num"][o], S2.softmax(D["z"][o], st, r), t)
            self.memo[k] = p
        return self.memo[k]

    def row(self, name, base, shuffle=False):
        v = J.judge(self.pred(base), self.pred(name, shuffle), self.t, self.boot, roi=False)
        m = J.aligned(self.pred(name, shuffle), self.t)[1]
        t = self.t
        return {"印": key(name) if name[0] != "=" else name, "基準": key(base) if base[0] != "=" else base, "年": f"{self.years[0]}〜{self.years[-1]}", "判定": v.result,
                "損失": round(v.detail["損失 候補"], 4), "差": [round(x, 4) for x in v.detail["損失の差"]],
                "単複3着内": [round(float(x), 2) for x in (t.tan[m].mean(), t.fuku[m].mean(), 100 * (t.rk[m] <= 3).mean())], "警告": [w for w in v.warn if "速度" not in w]}


def rows():
    return json.load(open(LOG, encoding="utf-8")) if os.path.exists(LOG) else []


def keep(row, why):
    """結果を残す。同じ印・基準・年の行は置き換える"""
    R = [x for x in rows() if (x["印"], x["基準"], x["年"], x["用途"]) != (row["印"], row["基準"], row["年"], why)]
    with open(LOG + ".tmp", "w", encoding="utf-8") as f:
        json.dump(R + [{"用途": why, **row}], f, ensure_ascii=False, indent=0)
    os.replace(LOG + ".tmp", LOG)
    print(why, row, flush=True)
    return row


# ---- まとめて試す
def combos(mode, base, over):
    k0 = parse(base)[0]
    tail = "".join("@" + x for x in base.split("@")[1:])
    names = [k for k in BI.KIND if k != "B0"]
    if mode == "out":
        return [base + f"-{k}" if not tail else base.split("@")[0] + f"-{k}" + tail for k in names if k in k0 and (not over or k in over)]
    if mode == "in":
        return [base.split("@")[0] + f"+{k}" + tail for k in names if k not in k0 and (not over or k in over)]
    over = over or [k for k in names if k in k0]
    rest = base.split("@")[0] + "".join(f"-{k}" for k in over)
    return [rest + "".join(f"+{k}" for k in c) + tail for i in range(len(over), -1, -1) for c in itertools.combinations(over, i)]


def main():
    cmd = ARGS[0]
    if cmd == "list":
        for k, (nm, when, _, items) in BI.KIND.items():
            print(k, nm, f"［{when}］", " ".join(c for c, _ in items))
        print("種類", len(BI.KIND), "項目", sum(len(v[3]) for v in BI.KIND.values()))
    elif cmd in ("plan", "run"):
        a = ARGS[1:]
        over = a[a.index("--") + 1:] if "--" in a else []
        a = a[:a.index("--")] if "--" in a else a
        base = a[1] if len(a) > 1 else "S+G1+G2+G3"
        C = combos(a[0], base, over)
        F = Field(SEL)
        sec = predict(base, SEL)["sec"]
        left = [c for c in C if not os.path.exists(os.path.join(OUT, hashlib.sha1(key(c).encode()).hexdigest()[:16], f"{SEL[-1]}.npz"))]
        print(f"{len(C):,}通り（残り {len(left):,}）。1通り 約{sec * len(SEL) * len(SEEDS) / 60:.1f}分 → 残り 約{sec * len(SEL) * len(SEEDS) * len(left) / 3600:.1f}時間", flush=True)
        if cmd == "run":
            for c in C:
                if parse(c)[0] - {"B0"}:
                    keep(F.row(c, base), {"out": "1つ抜き", "in": "1つ足し", "all": "総当たり"}[a[0]])
    elif cmd == "one":
        F = Field(SEL)
        for c in ARGS[1:]:
            keep(F.row(c, "S+G1+G2+G3"), "手で指定")
    elif cmd == "show":
        for x in sorted(rows(), key=lambda x: (x["用途"], x["損失"])):
            print(x["用途"], x["年"], x["印"], x["損失"], x["差"], x["判定"], x["単複3着内"], sep="\t")
    elif cmd == "doc":
        import benter_doc
        benter_doc.write()


if __name__ == "__main__":
    main()
