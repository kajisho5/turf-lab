# -*- coding: utf-8 -*-
"""Benter型移行 段階0: 今の成績の再現（a）と、2022年以前の期間外予測（b）。決まりは PREREG_benter_s0_20261227.md。
使い方: python backtest/benter_s0.py a          # 固定済みモデルを2023年以降で再計算（合っているかを見るだけ）
        python backtest/benter_s0.py b jra|nar  # 年ごとに学習した複製で 2018〜2022年を予測し、pred_<mode>.npz に残す
        python backtest/benter_s0.py c jra|nar  # b の予測を採点する（2019〜2022年）
        python backtest/benter_s0.py q 本体.tbl cand.tbl chokyo.tbl 時系列.txt  # 中央だけ。10分前・確定オッズの市場確率と比べる
"""
import hashlib
import json
import os
import re
import sys

ARGS = sys.argv[1:]
sys.argv = ["x"]
os.environ.update(LTR_NEWFEATS="pre", LTR_NODMS="1", LTR_TC="1", LTR_TIME="2")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lightgbm as lgb                       # noqa: E402
import numpy as np                           # noqa: E402
from scipy.optimize import minimize_scalar   # noqa: E402

import bt_train_ltr as T                     # noqa: E402
from eval_bets import pay_single             # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
WORK = os.path.join(HERE, "nardata")
SRC = {"jra": os.path.join(WORK, "bt_jra.jsonl"), "nar": os.path.join(WORK, "bt_all.jsonl")}
F43 = list(T.FEATS)
F31 = [f for f in F43[:33] if f not in ("sir", "tc")]
BASE = {"jra": (77.8, 81.5, None), "nar": (83.9, 89.3, 52419)}
END = {"jra": "20260712", "nar": "20261111"}
YEARS = (2018, 2019, 2020, 2021, 2022)
# 学習の設定は本番と同じ（bt_train_ltr.py・bt_time_feats.py から写した）
P_LTR = {"objective": "lambdarank", "metric": "None", "learning_rate": 0.05, "num_leaves": 31, "min_data_in_leaf": 100, "feature_fraction": 0.8,
         "bagging_fraction": 0.8, "bagging_freq": 1, "label_gain": [2 ** i - 1 for i in range(30)], "verbose": -1, "seed": 42}
P_RES = {"objective": "regression", "metric": "None", "learning_rate": 0.05, "num_leaves": 31, "min_data_in_leaf": 100, "feature_fraction": 0.8,
         "bagging_fraction": 0.8, "bagging_freq": 1, "verbose": -1, "seed": 42}
DAY = re.compile(r'"d": ?"(\d{8})"')
SEED, NBOOT = 20261227, 10000


def z(v):
    s = v.std()
    return (v - v.mean()) / s if s > 0 else v * 0


def races(mode, lo, hi):
    """1レースずつ {d, rid, X, rk, n, pop, tan, fuku}。着順のある馬が5頭以上のレースだけ"""
    F = F31 if mode == "jra" else F43
    with open(SRC[mode], encoding="utf-8") as f:
        for line in f:
            m = DAY.search(line, 0, 200)
            if not lo <= m.group(1) <= hi:
                continue
            rc = json.loads(line)
            hs = [h for h in rc["h"] if h.get("rk") is not None]
            if len(hs) < 5:
                continue
            pay = rc.get("pay") or {}
            u = [str(int(h["n"])) for h in hs]
            yield {"d": rc["d"], "rid": rc["rid"], "tc": rc["tc"], "X": np.array([[T.fval(h, rc, k) for k in F] for h in hs], np.float64),
                   "rk": np.array([int(h["rk"]) for h in hs]), "n": u, "pop": [h.get("pop") for h in hs], "has": bool(pay.get("tan")),
                   "tan": np.array([pay_single(pay.get("tan"), k) for k in u], float), "fuku": np.array([pay_single(pay.get("fuku"), k) for k in u], float)}


def part_a():
    ok = True
    for mode in ("jra", "nar"):
        L = lgb.Booster(model_file=os.path.join(HERE, "ltr_model_jra.txt" if mode == "jra" else "ltr_model_t.txt"))
        R = None if mode == "jra" else lgb.Booster(model_file=os.path.join(HERE, "ltr_res_model_t.txt"))
        assert L.feature_name() == (F31 if mode == "jra" else F43), (L.feature_name(), F31)
        n = nopay = 0
        a, b = [], []
        for r in races(mode, "20230101", END[mode]):
            if mode == "jra" and not r["has"]:
                nopay += 1
                continue
            s = L.predict(r["X"])
            if R is not None:
                s = z(s) + 2.0 * z(R.predict(r["X"]))
            i = int(np.argsort(-s, kind="stable")[0])
            n += 1
            nopay += not r["has"]
            a.append((r["rk"][i] <= 3, r["fuku"][i] > 0, r["rk"][i] == 1, r["tan"][i], r["fuku"][i]))
            j = [k for k, p in enumerate(r["pop"]) if p == 1]
            if j:
                b.append((r["rk"][j[0]] <= 3, r["fuku"][j[0]] > 0, r["rk"][j[0]] == 1, r["tan"][j[0]], r["fuku"][j[0]]))
        A, Bm = np.array(a, float).mean(0) * [100, 100, 100, 1, 1], np.array(b, float).mean(0) * [100, 100, 100, 1, 1]
        t, f, c = BASE[mode]
        good = abs(A[3] - t) <= 0.1 + 1e-9 and abs(A[4] - f) <= 0.1 + 1e-9 and (c is None or n == c)
        ok &= good
        print(f"{mode}: {n:,}R（払戻の記録なし {nopay:,}） ◎ 3着内{A[0]:.2f} 払戻基準{A[1]:.2f} 1着{A[2]:.2f} 単{A[3]:.3f} 複{A[4]:.3f}"
              f"  基準 単{t} 複{f} {c or ''} → {'一致' if good else '不一致'}\n     1番人気 {Bm.round(2)} {len(b):,}R", flush=True)
    return ok


def part_b(mode):
    """年 Y より前だけで学習した複製で Y年を予測する。保存: レースごとの区切り・馬番・着順・払戻・点数"""
    R = [r for r in races(mode, "00000000", f"{YEARS[-1]}1231")]
    F = F31 if mode == "jra" else F43
    X = np.vstack([r.pop("X") for r in R]).astype(np.float32)
    n = np.array([len(r["rk"]) for r in R])
    st = np.concatenate([[0], np.cumsum(n)[:-1]])
    rk = np.concatenate([r["rk"] for r in R])
    d = np.array([int(r["d"]) for r in R])
    fn = np.repeat(n, n)
    dd = np.repeat(d, n)
    rel = np.maximum(0, fn - rk + 1)
    cat = "auto" if mode == "jra" else ["tc"]
    print(f"{mode}: {len(R):,}R {len(X):,}頭 {d.min()}〜{d.max()}", flush=True)
    s1, s2 = np.full(len(X), np.nan), np.full(len(X), np.nan)
    pop = np.array([p or 0 for r in R for p in r["pop"]], int)
    for Y in YEARS:
        a, b = dd < Y * 10000, dd // 10000 == Y
        w = None
        if mode == "jra":                                      # 半減期3年（学習の終わりからの年数。月まで見る）
            w = 0.5 ** (np.maximum(0, (Y - dd[a] // 10000) + (1 - dd[a] // 100 % 100) / 12) / 3)
        D = lgb.Dataset(X[a], rel[a], group=n[d < Y * 10000], weight=w, feature_name=F, categorical_feature=cat)
        s1[b] = lgb.train(P_LTR, D, 400).predict(X[b])
        if mode == "nar":
            k = a & (pop > 0)
            g = np.minimum(pop, 12) * 100 + fn
            c, h = np.bincount(g[k], minlength=2000), np.bincount(g[k], rk[k] <= 3, minlength=2000)
            y = (rk[k] <= 3) - (h / np.maximum(c, 1))[g[k]]
            s2[b] = lgb.train(P_RES, lgb.Dataset(X[k], y, feature_name=F, categorical_feature=cat), 300).predict(X[b])
        print(Y, "学習", f"{(d < Y * 10000).sum():,}R", flush=True)
    keep = dd // 10000 >= YEARS[0]
    kr = d // 10000 >= YEARS[0]
    score = s1.copy()
    if mode == "nar":                                          # 本番と同じ合わせ方（順位学習の平均・幅に戻す）
        for i, m in zip(st[kr], n[kr]):
            v = slice(i, i + m)
            c = z(s1[v]) + 2.0 * z(s2[v])
            score[v] = s1[v].mean() + s1[v].std() * (c / c.std() if c.std() > 0 else c * 0)
    RR = [r for r, k in zip(R, kr) if k]
    out = os.path.join(WORK, f"benter_s0_{mode}.npz")
    np.savez(out, rid=np.array([r["rid"] for r in RR]), day=d[kr], n=n[kr], num=np.array([int(u) for r in RR for u in r["n"]]), rk=rk[keep], pop=pop[keep],
             score=score[keep], ltr=s1[keep], res=s2[keep], tan=np.concatenate([r["tan"] for r in RR]), fuku=np.concatenate([r["fuku"] for r in RR]),
             has=np.array([r["has"] for r in RR]))
    print("予測値の sha256", hashlib.sha256(score[keep].tobytes()).hexdigest())


def soft(v, st, r):
    e = np.exp(v - np.maximum.reduceat(v, st)[r])
    return e / np.add.reduceat(e, st)[r]


def nll(p, win, st):
    k = np.add.reduceat(win.astype(float), st)
    return -np.add.reduceat(np.where(win, np.log(np.clip(p, 1e-300, 1)), 0), st) / k


def part_c(mode):
    D = np.load(os.path.join(WORK, f"benter_s0_{mode}.npz"))
    n0, y0 = D["n"], D["day"] // 10000
    s0 = np.concatenate([[0], np.cumsum(n0)[:-1]])
    one = np.add.reduceat((D["rk"] == 1).astype(int), s0) > 0
    use = D["has"] & one
    print(f"{mode}: 対象外 {np.bincount(y0[~use] - 2018, minlength=5).tolist()}（2018〜2022年。単勝の払戻の記録なし、または1着の記録なし）")
    row = np.repeat(use, n0)
    n, day = n0[use], D["day"][use]
    st = np.concatenate([[0], np.cumsum(n)[:-1]])
    r = np.repeat(np.arange(len(n)), n)
    G = {k: D[k][row] for k in ("num", "rk", "pop", "score", "tan", "fuku")}
    win, yr = G["rk"] == 1, (day // 10000)
    p, Ts = np.full(len(r), np.nan), {}
    for Y in YEARS[1:]:
        tr = yr < Y
        rt = np.repeat(tr, n)
        s_ = np.concatenate([[0], np.cumsum(n[tr])[:-1]])
        r_ = np.repeat(np.arange(tr.sum()), n[tr])
        T_ = minimize_scalar(lambda t: nll(soft(G["score"][rt] / t, s_, r_), win[rt], s_).mean(), bounds=(0.2, 5), method="bounded").x
        Ts[Y] = round(float(T_), 4)
        te = np.repeat(yr == Y, n)
        p[te] = soft(G["score"] / T_, st, r)[te]
    te = yr >= YEARS[1]
    top = np.lexsort((-G["score"], r))[st]
    fav = np.where(np.add.reduceat((G["pop"] == 1).astype(int), st) > 0, np.lexsort((G["pop"] != 1, r))[st], -1)
    L, U = nll(p, win, st), np.log(n)
    di = np.unique(day[te], return_inverse=True)[1]
    ix = np.random.default_rng(SEED).integers(0, di.max() + 1, (NBOOT, di.max() + 1))

    def ci(x, m=None):
        m = np.ones(len(di), bool) if m is None else m
        a, c = np.bincount(di[m], x[m], di.max() + 1), np.bincount(di[m], minlength=di.max() + 1).astype(float)
        q = a[ix].sum(1) / c[ix].sum(1)
        return [round(float(v), 4) for v in (x[m].mean(), np.percentile(q, 2.5), np.percentile(q, 97.5))]
    f = fav[te]
    res = {"レース": int(te.sum()), "開催日": int(di.max() + 1), "T": Ts, "対数損失": ci(L[te]), "対数損失 一様": ci(U[te]), "差": ci((L - U)[te])}
    for nm, i, m in (("◎", top[te], None), ("1番人気", np.maximum(f, 0), f >= 0)):
        res[nm] = {"単ROI": ci(G["tan"][i], m), "複ROI": ci(G["fuku"][i], m), "3着内": ci((G["rk"][i] <= 3) * 100.0, m), "1着": ci((G["rk"][i] == 1) * 100.0, m)}
    res["年ごと"] = {int(Y): [int((yr == Y).sum()), round(float(G["tan"][top[yr == Y]].mean()), 1), round(float(G["fuku"][top[yr == Y]].mean()), 1),
                          round(float(L[yr == Y].mean()), 4)] for Y in YEARS[1:]}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    with open(os.path.join(HERE, "store", "discovery", f"benter_s0_{mode}.json"), "w", encoding="utf-8") as g:
        json.dump(res, g, ensure_ascii=False, indent=1)


def part_q(src):
    import jra_matrix as JM
    M = JM.load(src)
    a = np.concatenate([[0], np.cumsum(M["n"])[:-1]])
    odds = {int(r): dict(zip(M["num"][i:i + m].astype(int).tolist(), M["odds"][i:i + m])) for r, i, m in zip(M["rid"], a, M["n"])}
    D = np.load(os.path.join(WORK, "benter_s0_jra.npz"))
    with open(os.path.join(HERE, "store", "discovery", "benter_s0_jra.json"), encoding="utf-8") as f:
        Ts = json.load(f)["T"]
    i, out, cnt = 0, [], {"対象": 0, "オッズなし": 0}
    for rid, day, m, has in zip(D["rid"], D["day"], D["n"], D["has"]):
        v = slice(i, i + m)
        i += m
        win = D["rk"][v] == 1
        if day // 10000 < YEARS[1] or not has or not win.any():
            continue
        cnt["対象"] += 1
        o = odds.get(int(rid), {})
        o = np.array([o[k][[1, 4]] if k in o else [np.nan, np.nan] for k in D["num"][v]])
        if not (o > 0).all():
            cnt["オッズなし"] += 1
            continue
        q = (1 / o) / (1 / o).sum(0)
        p = soft(D["score"][v] / Ts[str(day // 10000)], np.array([0]), np.zeros(m, int))
        out.append((day, *[-np.log(x[win]).mean() for x in (p, q[:, 0], q[:, 1])]))
    x = np.array(out)
    di = np.unique(x[:, 0], return_inverse=True)[1]
    ix = np.random.default_rng(SEED).integers(0, di.max() + 1, (NBOOT, di.max() + 1))
    c = np.bincount(di).astype(float)
    res = {**cnt, "比べた": len(x), "対数損失 現行・10分前・確定": x[:, 1:].mean(0).round(4).tolist()}
    for nm, j in (("現行−10分前", 2), ("現行−確定", 3)):
        e = x[:, 1] - x[:, j]
        b = np.bincount(di, e)[ix].sum(1) / c[ix].sum(1)
        res[nm] = [round(float(t), 4) for t in (e.mean(), *np.percentile(b, [2.5, 97.5]))]
    print(json.dumps(res, ensure_ascii=False))
    with open(os.path.join(HERE, "store", "discovery", "benter_s0_jra_market.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    if ARGS[0] == "q":
        part_q(ARGS[1:5])
        sys.exit()
    if ARGS[0] in "bc":
        (part_b if ARGS[0] == "b" else part_c)(ARGS[1])
    if ARGS[:1] == ["a"]:
        sys.exit(0 if part_a() else 1)
