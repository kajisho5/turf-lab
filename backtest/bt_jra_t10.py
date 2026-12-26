# -*- coding: utf-8 -*-
"""中央・単勝「発走10分前のオッズがどこで間違えているか」。決まりは backtest/PREREG_jra_t10_20261226.md に先に書いた。
出すのは集計だけ。
使い方: python backtest/bt_jra_t10.py --src 本体 cand chokyo 時系列 [--cache フォルダ] [--jobs 2]
        --fake … 本物の着順を使わず、偽データだけで動かす（動作の確認用）
"""
import argparse
import concurrent.futures as cf
import json
import multiprocessing as mp
import os
import sys

import lightgbm as lgb
import numpy as np
from scipy.optimize import minimize_scalar

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jra_matrix as JM   # noqa: E402

YEARS = list(range(2019, 2027))
SEL, FIN = range(2019, 2023), range(2023, 2027)
SEEDS = (1, 2, 3, 4, 5)
RULES = [(t, u, c) for t in (1.0, 1.1, 1.2, 1.3) for u in (None, 1.6) for c in (None, 50)]
MIN_SEL = 1000
TOP = 50.0
PARAMS = {"learning_rate": 0.03, "num_leaves": 15, "min_data_in_leaf": 200, "feature_fraction": 0.8, "lambda_l2": 10, "verbose": -1,
          "num_threads": 1, "deterministic": True, "force_row_wise": True, "data_random_seed": 1}
N_FAKE = 5
D = {}
TABLE = {}


def ready(M):
    """表に、レースの区切り・支持率・人気・年・日を足す"""
    n = M["n"]
    st = np.concatenate([[0], np.cumsum(n)[:-1]])
    race = np.repeat(np.arange(len(n)), n)
    o = M["odds"][:, 1]
    lq = -np.log(o)
    lq -= np.repeat(np.log(np.add.reduceat(1 / o, st)), n)
    day = np.repeat(M["rid"] // 10000, n)
    # 人気: オッズの小さい順（同じなら馬番順）
    order = np.lexsort((M["num"], o, race))
    pop = np.empty(len(o), int)
    pop[order] = np.arange(len(o)) - st[race]
    pay = M["pay"].copy()
    bad = np.isnan(pay)
    D.update(X=np.column_stack([lq.astype(np.float32), M["X"]]), n=n, st=st, race=race, o=o, fin=M["odds"][:, 4], lq=lq, day=day,
             year=day // 10000, pop=pop, pay=np.where(bad, 0, pay), win=M["rk"] == 1, use=~np.isin(race, race[bad]), num=M["num"])


def fake(seed):
    """偽の結果: オッズが正しい世界を作る。勝ち馬を「10分前の支持率どおりの確率」で引き直す。払戻は、その馬の確定オッズ。
    （はじめは「同じ人気どうしで結果を入れ替える」と決めたが、同じ人気の中でオッズの高い馬が割安になり、偽の儲けが出たのでやめた）"""
    rng = np.random.default_rng(1000 + seed)
    ok = D["use"]
    p = softmax(fit_a(ok, D["win"]) * D["lq"])
    c = np.cumsum(p)
    lo = np.concatenate([[0], c])[D["st"]]
    hit = np.searchsorted(c, lo + rng.random(len(D["n"])) * np.add.reduceat(p, D["st"]) * (1 - 1e-12))
    win = np.zeros(len(p), bool)
    win[np.clip(hit, D["st"], D["st"] + D["n"] - 1)] = True
    f = np.where(np.isnan(D["fin"]), D["o"], D["fin"])
    return win, np.where(win, f * 100, 0.0)


def softmax(z):
    m = np.maximum.reduceat(z, D["st"])
    e = np.exp(z - m[D["race"]])
    return e / np.add.reduceat(e, D["st"])[D["race"]]


def fit_a(rows, win):
    """オッズだけの当てはめ（レース内の合計を1にした時の、支持率の対数の係数）"""
    r = np.unique(D["race"][rows & win])

    def f(a):
        p = np.bincount(D["race"][win], softmax(a * D["lq"])[win], len(D["n"]))
        return -np.log(np.clip(p[r], 1e-12, 1)).mean()
    return float(minimize_scalar(f, bounds=(0.5, 1.6), method="bounded").x)


def one_year(job):
    """年 Y の見込み（種ごと）。返り値 (Y, 名前, 種の数×行の表, 回数, a)"""
    y, name, tag = job
    win, pay = (D["win"], D["pay"]) if tag == 0 else fake(tag)
    tr, sp, te = (D["use"] & (D["year"] <= y - 2)), (D["use"] & (D["year"] == y - 1)), D["year"] == y
    a = fit_a(tr | sp, win)
    X = D["X"]
    if name == "R":
        p0 = np.clip(softmax(a * D["lq"]), 1e-6, 1 - 1e-6)
        base = np.log(p0 / (1 - p0))
        lab, w, obj = win.astype(float), None, "binary"
    else:
        lab, w = np.minimum(pay / 100, TOP), 1 / D["o"]
        A = np.column_stack([np.ones(len(lab)), D["lq"]])
        s = np.sqrt(w[tr])
        c = np.linalg.lstsq(A[tr] * s[:, None], lab[tr] * s, rcond=None)[0]
        base, obj = A @ c, "regression"
    # 学習用の表（区切り済みの材料）は年が同じなら同じ。作り直さず、答え・重み・出発点だけを入れ替える
    if TABLE.get("y") != y:
        TABLE.clear()
        d = lgb.Dataset(X[tr], lab[tr], params=PARAMS).construct()
        TABLE.update(y=y, d=(d, lgb.Dataset(X[sp], lab[sp], reference=d, params=PARAMS).construct()))
    dtr, dsp = TABLE["d"]
    for d, m in ((dtr, tr), (dsp, sp)):
        d.set_label(lab[m])
        d.set_weight(None if w is None else w[m])
        d.set_init_score(base[m])
    out, its = [], []
    for s in SEEDS:
        b = lgb.train({**PARAMS, "objective": obj, "boost_from_average": False, "seed": s, "feature_fraction_seed": s}, dtr, 2000, valid_sets=[dsp],
                      callbacks=[lgb.early_stopping(100, verbose=False)])
        z = b.predict(X[te], num_iteration=b.best_iteration, raw_score=True) + base[te]
        if name == "R":
            p = 1 / (1 + np.exp(-z))
            r = D["race"][te]
            z = p / np.bincount(r, p, len(D["n"]))[r]
        out.append(z)
        its.append(b.best_iteration)
    return y, name, np.array(out), its, a


def predict(tags, jobs, names=("R", "V")):
    """全部の年の見込み（1点100円あたりの戻りの倍率）。{偽データの番号: ({名前: 種×行}, 確率, 学習の情報)}。0 が本物"""
    # 同じ年を続けて配る（表を使い回せる）。長い年から
    todo = [(y, m, k) for y in sorted(YEARS, reverse=True) if (D["year"] == y).any() for k in tags for m in names]
    out = {k: ({m: np.full((len(SEEDS), len(D["o"])), np.nan) for m in names}, np.full((len(SEEDS), len(D["o"])), np.nan), {}) for k in tags}
    with cf.ProcessPoolExecutor(jobs, mp_context=mp.get_context("fork")) as ex:      # 表は写さずに共有される
        for (_, _, k), (y, m, z, its, a) in zip(todo, ex.map(one_year, todo)):
            ev, prob, info = out[k]
            te = D["year"] == y
            if m == "R":
                prob[:, te] = z
                z = z * D["o"][te]
            ev[m][:, te] = z
            info[f"{m}{y}"] = {"iter": its, "a": round(a, 4)}
    return out


def pick(e, rule, years):
    t, u, c = rule
    m = np.isin(D["year"], list(years)) & D["use"] & (e >= t)
    if u:
        m &= e < u
    if c:
        m &= D["o"] <= c
    return m


def stat(m, pay, full=False):
    x = pay[m]
    if not len(x):
        return {"n": 0}
    s = np.sort(x)[::-1]
    r = {"n": len(x), "hit": int((x > 0).sum()), "roi": round(x.mean(), 1), "no10": round(s[10:].sum() / len(x), 1), "no30": round(s[30:].sum() / len(x), 1)}
    if full:
        d = np.unique(D["day"][m], return_inverse=True)[1]
        k, v = np.bincount(d).astype(float), np.bincount(d, x)
        rng = np.random.default_rng(7)
        i = rng.integers(0, len(k), (2000, len(k)))
        q = v[i].sum(1) / k[i].sum(1)
        r["ci"] = [round(float(np.percentile(q, p)), 1) for p in (2.5, 97.5)]
        r["avg_odds"] = round(float(D["o"][m].mean()), 1)
        r["year"] = {int(y): [int((D["year"][m] == y).sum()), round(float(x[D["year"][m] == y].mean()), 1)] for y in np.unique(D["year"][m])}
    return r


def choose(e, pay):
    g = [(stat(pick(e, r, SEL), pay), r) for r in RULES]
    ok = [(s["roi"], -i) for i, (s, _) in enumerate(g) if s["n"] >= MIN_SEL]
    return (g, RULES[-max(ok)[1]] if ok else None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", nargs="+", required=True)
    ap.add_argument("--cache")
    ap.add_argument("--jobs", type=int, default=os.cpu_count())
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--n-fake", type=int, default=N_FAKE)
    ap.add_argument("--out", default=os.path.join(HERE, "store", "discovery", "jra_t10.json"))
    a = ap.parse_args()
    M = JM.load(a.src[0] if len(a.src) == 1 else a.src, a.cache, a.jobs)
    ready(M)
    print(f"{len(D['n']):,}R {len(D['o']):,}頭  {D['day'].min()}〜{D['day'].max()}  使わない {dict(zip(JM.WHY + ('払戻を確定オッズで補った',), M['why'].tolist()))}")
    res = {"n_race": len(D["n"]), "why": M["why"].tolist()}
    print("偽データ（オッズどおりの確率で勝ち馬を引き直した世界。手順は本番と同じ）")
    res["fake"] = []
    every = predict(list(range(1, a.n_fake + 1)) + ([] if a.fake else [0]), a.jobs)
    for k in range(1, a.n_fake + 1):
        _, pay = fake(k)
        ev, _, _ = every[k]
        for m in ev:
            e = ev[m].mean(0)
            _, rule = choose(e, pay)
            f = stat(pick(e, rule, FIN), pay) if rule else None
            res["fake"].append([k, m, rule, f])
            print(f"  {k} {m} 選んだ決まり {rule}  最終 {f}", flush=True)
    if a.fake:
        return
    pay = D["pay"]
    ev, prob, info = every[0]
    res["info"] = info
    fin = np.isin(D["year"], list(FIN)) & D["use"]
    print("\n物差し（最終期間）")
    for nm, m in (("全馬", fin), ("1番人気(10分前)", fin & (D["pop"] == 0))):
        res[nm] = stat(m, pay, True)
        print(f"  {nm}: {res[nm]}")
    # 読み（勝ち馬に付けた確率）
    pm = np.full(len(D["o"]), np.nan)
    for y in YEARS:
        te = D["year"] == y
        if te.any():
            pm[te] = softmax(info[f"R{y}"]["a"] * D["lq"])[te]
    pr = prob.mean(0)
    w = D["win"] & fin
    r = D["race"][w]
    nll = lambda p: -np.log(np.bincount(r, p[w], len(D["n"]))[np.unique(r)])   # noqa: E731
    d = nll(pr) - nll(pm)
    rng = np.random.default_rng(7)
    b = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(2000)]
    res["nll"] = {"market": round(float(nll(pm).mean()), 5), "R": round(float(nll(pr).mean()), 5), "diff": round(float(d.mean()), 5),
                  "ci": [round(float(np.percentile(b, q)), 5) for q in (2.5, 97.5)]}
    print(f"  読み（小さいほど良い）: {res['nll']}")
    for m in ev:
        e = ev[m].mean(0)
        g, rule = choose(e, pay)
        print(f"\n[{m}] 選ぶ期間 2019〜2022")
        for s, q in g:
            print(f"   見込み≥{q[0]} 上限{q[1] or 'なし'} オッズ上限{q[2] or 'なし'}: {s}")
        res[m] = {"grid": [[q, s] for s, q in g], "rule": rule}
        if not rule:
            print("  1,000点以上買える決まりが無い")
            continue
        f = stat(pick(e, rule, FIN), pay, True)
        seeds = [stat(pick(ev[m][i], rule, FIN), pay) for i in range(len(SEEDS))]
        keep = f["roi"] > 100 and f["no10"] > 100 and all(s["roi"] > 100 for s in seeds)
        f["verdict"] = "合格" if f["ci"][0] > 100 else "記録を続ける価値あり" if keep else "不合格"
        res[m].update(final=f, seeds=seeds)
        print(f"  選んだ決まり {rule}\n  ★最終 {f}\n  種ごと {[(s['n'], s['roi']) for s in seeds]}", flush=True)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(res, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
