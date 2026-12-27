# -*- coding: utf-8 -*-
"""Benter型移行 段階7: 中央の最終試験。決まりは PREREG_benter_final_20261227.md。
使い方: python backtest/benter_final.py freeze 2022                       # 2022年までで全部の数字を決めて残す（store/discovery/benter_final_frozen_2022.json）
        python backtest/benter_final.py freeze 2021                       # 練習用（2022年で試す）
        python backtest/benter_final.py check オッズ時系列.txt.gz          # 成績を見ずに、件数・オッズ・材料の欠けだけを年ごとに出す
        python backtest/benter_final.py open 2021 オッズ時系列.txt.gz 2022  # 練習。2022年で試す
        python backtest/benter_final.py open 2022 オッズ時系列.txt.gz 2023 2024 2025 2026   # 本番。開けた年は記録に残り、2回目は断る
check と open は、環境変数 BENTER_END=2026 で作った表を使う。
"""
import concurrent.futures as cf
import gzip
import hashlib
import json
import os
import sys

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import lightgbm as lgb
import numpy as np
from scipy.optimize import minimize_scalar

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = ["x", "none"]
import benter_grid as G    # noqa: E402
import benter_judge as J   # noqa: E402
import benter_move as V    # noqa: E402
import benter_s0 as S0     # noqa: E402
import benter_s2 as S2     # noqa: E402
import benter_s3 as S3     # noqa: E402
import benter_s456 as B    # noqa: E402
import jra_matrix as JM    # noqa: E402

BASE = os.path.join(HERE, "nardata")                       # 2022年までの表
FIN = os.path.join(BASE, "final")                          # 固めたモデル（公開リポには入れない）
STORE = os.path.join(HERE, "store", "discovery")
MARK = "S+G1+G2+G3+H+J+R+K+A+P+O@hl=0@re=1"
LAST = "20260712"                                          # 現行の基準（単77.8・複81.5）を出した時の最後の日
LINE = (77.8, 81.5)


def frozen(E):
    return os.path.join(STORE, f"benter_final_frozen_{E}.json")


# ---- 1. 固める（E年までの成績だけ）
def tree(a):
    """E+1年を予測する木を1つ。benter_grid.fit と同じ手順で、木をファイルに残す"""
    E, s = a
    X, o, ry, r, rk = G.T["now"], G.T["opt"], G.T["ry"], G.T["r"], G.T["rk"]
    P = {**S2.P, "num_leaves": o["lv"], "feature_fraction": o["ff"]}

    def data(k, ref=None):
        sk, rr = J.seg(r[k])
        w = 0.5 ** ((ry[k].max() + 1 - ry[k]) / o["hl"]) if o["hl"] else np.ones(k.sum())
        return lgb.Dataset(X[k], np.zeros(k.sum()), reference=ref, params=P, free_raw_data=False).construct(), S2.objective(sk, rr, rk[k], w, 3 if o["lo"] == "P" else 1)
    a, b = (ry >= E - o["yr"]) & (ry <= E - 1), ry == E
    d, f = data(a)
    v = data(b, d)[0]
    sb, rb = J.seg(r[b])
    m = lgb.train({**P, "seed": s, "objective": f}, d, 600, valid_sets=[v], feval=lambda z, _: ("loss", S2.loss(S2.softmax(z, sb, rb), rk[b], sb), False),
                  callbacks=[lgb.early_stopping(50, verbose=False)])
    it = m.best_iteration
    d, f = data((ry >= E + 1 - o["yr"]) & (ry <= E))       # 止める本数を決めた年も足して、同じ本数で学習し直す
    m = lgb.train({**P, "seed": s, "objective": f}, d, it)
    path = os.path.join(FIN, f"f_{E}_{s}.txt")
    m.save_model(path)
    return {"種": s, "本数": it, "sha256": hashlib.sha256(open(path, "rb").read()).hexdigest()}


def freeze(E):
    os.makedirs(FIN, exist_ok=True)
    G.load()
    G.T["now"], G.T["opt"], names = G.matrix(MARK)
    with cf.ProcessPoolExecutor(2, mp_context=G.mp.get_context("fork")) as ex:
        trees = list(ex.map(tree, [(E, s) for s in G.SEEDS]))
    R = {"印": MARK, "最後の年": E, "列": names, "木": trees}
    # 合成と補正: E年までの「その年より前だけで学習した予測」で当てる
    M = V.market("朝用")
    yr = M["day"] // 10000
    k = yr <= E
    fit = lambda Z, k, D=M: S3.Fit(Z[k], D["rk"][k], D["rid"][k], D["day"][k]).solve()       # noqa: E731
    R["合成（ln f・ln q10）"] = fit(np.column_stack([M["lnf"], M["lnq"]]), k).tolist()
    R["オッズだけ（ln q10）"] = fit(M["lnq"][:, None], k).tolist()
    years = tuple(y for y in range(2017, E + 1))
    Z = np.column_stack([M["lnf"], M["lnq"]])
    p, _ = B.walk(M, lambda k: Z[k], years, 2016)
    use = k & (yr >= 2017)
    lp = np.log(np.where(use, p, 1))
    Q = np.column_stack((lp, lp ** 2))
    R["補正（ln p・(ln p)²）"] = fit(Q, use).tolist()
    assert B.rising("A", np.array(R["補正（ln p・(ln p)²）"])), "補正で上下が逆になる"
    # 買う条件: 配当の比と閾値（年ごとの p は、その年より前だけで当てたもの）
    q, _ = B.walk(M, lambda k: Q[k], years[1:], 2017)
    M["p"] = np.where(yr == 2017, p, np.where(use, q, np.nan))
    w = V.winners(M) & use
    X, y = V.pay_cols({**M, "p": np.where(use, M["p"], 1)}, "b4"), np.log(M["ofin"] / M["now"])
    c = np.linalg.lstsq(X[w], y[w], rcond=None)[0]
    R["配当の比（定数・d・ln q10・c・(ln q10)²）"], R["平均に戻す倍率"] = c.tolist(), float(np.exp(y[w] - X[w] @ c).mean())
    odds = np.full(len(yr), np.nan)
    for Y in years[1:]:                                    # 閾値を選ぶ年の比は、その年より前の勝ち馬だけで当てる
        i, o = w & (yr < Y), yr == Y
        b = np.linalg.lstsq(X[i], y[i], rcond=None)[0]
        odds[o] = M["now"][o] * np.exp(X[o] @ b) * np.exp(y[i] - X[i] @ b).mean()
    tan = B.payouts(M)
    ev, g = M["p"] * odds, {}
    sel = (yr >= 2018) & (yr <= E) & np.isfinite(tan)
    for t in B.GRID:
        h = sel & (ev >= t)
        g[t] = (int(h.sum()), float(tan[h].mean()) if h.any() else 0.0)
    ok = [t for t in B.GRID if g[t][0] >= 300]
    R["閾値の候補［点数・回収率］"] = {str(t): [a, round(b, 2)] for t, (a, b) in g.items()}
    R["閾値"] = max(ok, key=lambda t: (g[t][1], -t)) if ok else None
    # 現行（順位学習の点数）を確率にする温度。2018〜E年の「その年より前だけで学習した複製」で当てる
    D = np.load(os.path.join(BASE, "benter_s0_jra.npz"))
    s_ = np.concatenate([[0], np.cumsum(D["n"])[:-1]])
    u = D["has"] & (np.add.reduceat((D["rk"] == 1).astype(int), s_) > 0) & (D["day"] // 10000 <= E)
    row, n = np.repeat(u, D["n"]), D["n"][u]
    a, r = np.concatenate([[0], np.cumsum(n)[:-1]]), np.repeat(np.arange(len(n)), n)
    R["現行の温度"] = float(minimize_scalar(lambda t: S0.nll(S0.soft(D["score"][row] / t, a, r), D["rk"][row] == 1, a).mean(), bounds=(0.2, 5), method="bounded").x)
    R["現行のモデル"] = {"ファイル": "ltr_model_jra.txt", "sha256": hashlib.sha256(open(os.path.join(HERE, "ltr_model_jra.txt"), "rb").read()).hexdigest()}
    with open(frozen(E), "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in R.items() if k != "列"}, ensure_ascii=False, indent=1))


# ---- 2. 試す年の表
def odds_of(path, years):
    od = {}
    with gzip.open(path, "rt", encoding="ascii", errors="replace") as f:
        for line in f:
            if len(line) > 260 and line[15:19] in years and line[:3] in ("T30", "T10", "FIN"):
                rid, tag, d = JM.ts_odds(line)
                od.setdefault(int(rid), {})[tag] = d
    return od


def rows_of(years):
    """表の中の、選んだ年の行。ほかの年の行には触らない"""
    G.load()
    T = G.T
    day = np.repeat(S2.table()["day"], T["n"])
    k = np.isin(day // 10000, years) & (day <= int(LAST))
    return k, {"rid": np.repeat(T["rid"], T["n"])[k], "num": T["num"][k], "day": day[k]}


def attach(A, od):
    """10分前・30分前・確定のオッズ（無ければ0）"""
    for c, t in (("o10", "T10"), ("o30", "T30"), ("ofin", "FIN")):
        A[c] = np.array([(od.get(r, {}).get(t) or {}).get(u, 0) for r, u in zip(A["rid"].tolist(), A["num"].tolist())], float)
    return A


def check(path):
    """成績（着順・払戻）は使わない"""
    ys = tuple(range(2019, 2027))
    k, A = rows_of(ys)
    attach(A, odds_of(path, {str(y) for y in ys}))
    st, r = J.seg(A["rid"])
    y = A["day"] // 10000
    X, _, names = G.matrix(MARK)
    X = X[k]
    sf = X[:, names.index("sf")]
    print("年 レース 頭 障害 10分前オッズの欠けるレース 30分前オッズの無い馬 確定オッズの無い馬 最後の日")
    for Y in ys:
        a = y[st] == Y
        print(Y, int(a.sum()), int((y == Y).sum()), int((sf[st][a] == 2).sum()), int((np.minimum.reduceat(A["o10"], st)[a] <= 0).sum()), int((A["o30"][y == Y] == 0).sum()),
              int((A["ofin"][y == Y] == 0).sum()), int(A["day"][y == Y].max()))
    old = y <= 2022
    miss = {c: [float(np.isnan(X[y == Y, i]).mean()) for Y in ys] for i, c in enumerate(names)}
    print("欠けの割合が、2019〜2022年の範囲から3ポイント以上はずれる列（2019〜2026年）")
    for c, v in miss.items():
        lo, hi = min(v[:4]), max(v[:4])
        if any(x < lo - .03 or x > hi + .03 for x in v[4:]):
            print(" ", c, [round(x, 3) for x in v])
    print("平均が、2019〜2022年の平均から0.5標準偏差以上はずれる列（2019〜2026年）")
    for i, c in enumerate(names):
        mu, sd = np.nanmean(X[old, i]), np.nanstd(X[old, i])
        v = [(np.nanmean(X[y == Y, i]) - mu) / max(sd, 1e-9) for Y in ys]
        if max(abs(x) for x in v[4:]) >= .5:
            print(" ", c, [round(float(x), 2) for x in v])
    print("列の数", len(names))


def guard(E, years, path):
    """本番（E=2022）は、同じ年を2回開けない"""
    if E != 2022:
        return
    log = os.path.join(STORE, "benter_final_opened.json")
    done = json.load(open(log, encoding="utf-8")) if os.path.exists(log) else []
    again = sorted(set(years) & {y for x in done for y in x["年"]})
    if again:
        sys.exit(f"もう開けた年: {again}。同じ年でもう一度は試さない（PREREG_benter_final_20261227.md）")
    with open(log, "w", encoding="utf-8") as f:
        json.dump(done + [{"年": years, "固めた数字の sha256": hashlib.sha256(open(frozen(E), "rb").read()).hexdigest()}], f, ensure_ascii=False, indent=1)


# ---- 3. 開ける
def open_years(E, path, years):
    Z = json.load(open(frozen(E), encoding="utf-8"))
    for t in Z["木"]:
        p = os.path.join(FIN, f"f_{E}_{t['種']}.txt")
        assert hashlib.sha256(open(p, "rb").read()).hexdigest() == t["sha256"], "固めた木と違う"
    k, A = rows_of(years)
    X, _, names = G.matrix(MARK)
    assert names == Z["列"], "列の並びが違う"
    z = np.zeros(int(k.sum()))
    for t in Z["木"]:
        z += lgb.Booster(model_file=os.path.join(FIN, f"f_{E}_{t['種']}.txt")).predict(X[k], num_threads=4) / len(Z["木"])
    A["z"], A["sf"] = z, X[k][:, names.index("sf")]
    attach(A, odds_of(path, {str(y) for y in years}))
    guard(E, years, path)
    # 結果と現行の点数（ここで初めて成績を読む）
    mode = lgb.Booster(model_file=os.path.join(HERE, "ltr_model_jra.txt"))
    old = {}
    if E < 2022:                                           # 練習の年は現行の学習に入っているので、その年より前だけで学習した複製を使う
        D = np.load(os.path.join(BASE, "benter_s0_jra.npz"))
        old = dict(zip(zip(np.repeat(D["rid"], D["n"]).astype(np.int64).tolist(), D["num"].tolist()), D["score"].tolist()))
    pos = {x: i for i, x in enumerate(zip(A["rid"].tolist(), A["num"].tolist()))}
    for c in ("rk", "pop", "tan", "fuku", "ltr"):
        A[c] = np.full(len(z), np.nan)
    A["has"] = np.zeros(len(z), bool)
    for r in S0.races("jra", f"{min(years)}0101", LAST):
        if int(r["d"][:4]) not in years or not r["has"]:
            continue
        i = np.array([pos[int(r["rid"]), int(u)] for u in r["n"]])
        s = [old[int(r["rid"]), int(u)] for u in r["n"]] if old else mode.predict(r["X"])
        A["rk"][i], A["pop"][i], A["tan"][i], A["fuku"][i], A["ltr"][i], A["has"][i] = r["rk"], [x or 0 for x in r["pop"]], r["tan"], r["fuku"], s, True
    A = {c: v[A["has"]] for c, v in A.items() if c != "has"}
    o = np.lexsort((A["num"], A["rid"]))
    A = {c: v[o] for c, v in A.items()}
    assert all(np.isfinite(A[c]).all() for c in ("rk", "tan", "fuku", "ltr", "z"))
    prob(A, Z)
    np.savez(os.path.join(FIN, f"rows_{E}_{years[0]}_{years[-1]}.npz"), **A)
    R = {"固めた数字": os.path.basename(frozen(E)), "年": years, "期間": [int(A["day"].min()), int(A["day"].max())]} | score(A, Z)
    out = os.path.join(STORE, f"benter_final_{E}_{years[0]}_{years[-1]}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False, indent=1))


def prob(A, Z):
    """固めた数字だけで、確率4つと買う時の期待値を付ける"""
    st, r = J.seg(A["rid"])
    A["pf"] = S2.softmax(A["z"], st, r)                    # 朝の f（オッズなし）
    A["pold"] = S2.softmax(A["ltr"] / Z["現行の温度"], st, r)
    A["full"] = (np.minimum.reduceat(A["o10"], st) > 0)[r]  # 全馬に10分前オッズがある
    q = np.where(A["o10"] > 0, 1 / np.where(A["o10"] > 0, A["o10"], 1), 1e-9)
    lq = np.log(q / np.add.reduceat(q, st)[r])
    lf = np.log(A["pf"])
    a, b = Z["合成（ln f・ln q10）"]
    lp = np.log(S2.softmax(a * lf + b * lq, st, r))
    c, d = Z["補正（ln p・(ln p)²）"]
    A["p"] = np.where(A["full"], S2.softmax(c * lp + d * lp ** 2, st, r), A["pf"])          # オッズの欠けるレースは f のまま
    A["pq"] = S2.softmax(Z["オッズだけ（ln q10）"][0] * lq, st, r)
    with np.errstate(invalid="ignore"):                    # 30分前のオッズが無い馬・レースは、動き0とする（前の回と同じ）
        mv = np.nan_to_num(V.share(A["o10"], st, r) - V.share(A["o30"], st, r))
    w = np.array(Z["配当の比（定数・d・ln q10・c・(ln q10)²）"])
    A["ratio"] = np.exp(np.column_stack((np.ones(len(lq)), mv, lq, np.log(A["p"]) - lq, lq ** 2)) @ w) * Z["平均に戻す倍率"]
    A["ev"] = A["p"] * A["o10"] * A["ratio"]


def top(p, st, r):
    """レースごとの一番高い馬の行（同じなら馬番の小さい方）"""
    return np.lexsort((-p, r))[st]


def score(A, Z):
    st, r = J.seg(A["rid"])
    yr = A["day"][st] // 10000
    Y = [int(y) for y in np.unique(yr)]
    boot = J.Boot(A["day"][st])
    R = {"対象レース": len(st), "年ごとのレース": {y: int((yr == y).sum()) for y in Y}, "障害": int((A["sf"][st] == 2).sum()), "10分前オッズの欠けるレース": int((~A["full"][st]).sum())}
    # ◎
    fav = np.full(len(st), -1)
    i = np.flatnonzero(A["pop"] == 1)
    fav[r[i[::-1]]] = i[::-1]
    pick = {"新AI（10分前オッズ込みの p）": top(A["p"], st, r), "新AI（朝の f）": top(A["pf"], st, r), "現行": np.array([a + int(np.argsort(-A["ltr"][a:b], kind="stable")[0]) for a, b in zip(st, np.r_[st[1:], len(r)])])}
    val = {k: np.column_stack((A["tan"][v], A["fuku"][v], 100.0 * (A["rk"][v] <= 3), 100.0 * (A["rk"][v] == 1))) for k, v in pick.items()}
    hf = fav >= 0
    val["1番人気"] = np.where(hf[:, None], np.column_stack((A["tan"][fav], A["fuku"][fav], 100.0 * (A["rk"][fav] <= 3), 100.0 * (A["rk"][fav] == 1))), np.nan)
    ci = lambda x: [round(float(v), 2) for v in boot.ci(x)]      # noqa: E731
    R["1番人気の無いレース"] = int((~hf).sum())
    R["◎［単・複・3着内・1着］"] = {k: [ci(v[:, j]) for j in range(4)] if k != "1番人気" else [round(float(np.nanmean(v[:, j])), 2) for j in range(4)] for k, v in val.items()}
    R["◎ 年ごと［単・複・3着内・1着］"] = {k: {y: [round(float(np.nanmean(v[yr == y, j])), 1) for j in range(4)] for y in Y} for k, v in val.items()}
    dif = lambda a, b: [ci(np.nan_to_num(val[a][:, j] - val[b][:, j])) for j in range(3)]      # noqa: E731
    n1, n2 = "新AI（10分前オッズ込みの p）", "新AI（朝の f）"
    R["◎の差［単・複・3着内］"] = {f"{a} − {b}": dif(a, b) for a, b in ((n1, "現行"), (n1, "1番人気"), (n2, "現行"), (n2, "1番人気"), (n1, n2))}
    # 損失（全馬に10分前オッズがあるレース）
    y = (A["rk"] == 1).astype(float)
    cnt = np.add.reduceat(y, st)
    ok = A["full"][st] & (cnt > 0)
    R["損失の対象"] = int(ok.sum())
    L = {k: -np.add.reduceat(y * np.log(A[c]), st) / np.maximum(cnt, 1) for k, c in (("新AI", "p"), ("朝の f", "pf"), ("現行", "pold"), ("オッズだけ", "pq"))}
    R["損失"] = {k: round(float(v[ok].mean()), 4) for k, v in L.items()}
    bk = J.Boot(A["day"][st][ok])
    yk = yr[ok]
    D = {}
    for a, b in (("新AI", "現行"), ("新AI", "オッズだけ"), ("朝の f", "現行"), ("朝の f", "オッズだけ")):
        e = (L[a] - L[b])[ok]
        D[f"{a} − {b}"] = {"差": [round(v, 5) for v in bk.ci(e)], "年ごと": {v: round(float(e[yk == v].mean()), 5) for v in Y}}
        flat = A["sf"][st][ok] < 2
        D[f"{a} − {b}"]["平地だけ"] = [round(v, 5) for v in J.Boot(A["day"][st][ok][flat]).ci(e[flat])]
    R["損失の差"] = D
    m = {k: v.mean(0) for k, v in val.items() if k != "1番人気"}
    both = {k: (float(val[k][hf, 2].mean()), float(val["1番人気"][hf, 2].mean())) for k in (n1, n2)}

    def lines(k, loss):
        return {"① 現行より正確": bool(D[f"{loss} − 現行"]["差"][2] < 0), "① オッズだけより正確": bool(D[f"{loss} − オッズだけ"]["差"][2] < 0),
                f"② 単 {LINE[0]} 以上": bool(m[k][0] >= LINE[0]), f"② 複 {LINE[1]} 以上": bool(m[k][1] >= LINE[1]), "③ 3着内が1番人気以上": bool(both[k][0] >= both[k][1])}
    R["段階7の合格条件"] = lines(n1, "新AI")
    R["段階7"] = "合格" if all(R["段階7の合格条件"].values()) else "不合格"
    v = lines(n2, "朝の f")
    R["参考: 朝の f の◎"] = {k: v[k] for k in v if "オッズだけ" not in k}
    # 較正（参考）
    f = A["full"]
    x, bs = S3.Fit(np.log(A["p"][f])[:, None], A["rk"][f], A["rid"][f], A["day"][f]).boot()
    dc = B.deciles(A["p"][f], (A["rk"][f] == 1).astype(float), A["day"][f])
    R["参考: 確率のずれ"] = {"傾き": [round(float(v), 4) for v in (x[0], *np.percentile(bs[:, 0], [2.5, 97.5]))], "10等分のうち入った数": int(sum(v[4] for v in dc)), "10等分": dc}
    # 買い目（平地・全馬に10分前オッズがあるレース）
    can = A["full"][st] & (A["sf"][st] < 2)
    buy = can[r] & (A["ev"] >= (Z["閾値"] or np.inf))
    n, ret = np.add.reduceat(buy.astype(float), st)[can], np.add.reduceat(np.where(buy, A["tan"], 0.0), st)[can]
    bb, yb = J.Boot(A["day"][st][can]), yr[can]
    q = 100 * (bb.w @ np.bincount(bb.i, ret / 100)) / np.maximum(bb.w @ np.bincount(bb.i, n), 1e-9)
    big = np.sort(ret)[::-1][:5].sum()
    lo, hi = np.percentile(q, [2.5, 97.5])
    R["買い目（◎とは別）"] = {"対象": int(can.sum()), "購入レース": int((n > 0).sum()), "点数": int(n.sum()), "的中": int((ret > 0).sum()),
                       "回収率": [round(float(v), 2) for v in (ret.sum() / n.sum(), lo, hi)], "年ごと［点数・的中・回収率］": {v: [int(n[yb == v].sum()), int((ret[yb == v] > 0).sum()), round(float(ret[yb == v].sum() / max(n[yb == v].sum(), 1)), 1)] for v in Y},
                       "大きい払戻5本を除く": round(float((ret.sum() - big) / n.sum()), 1), "100%との比べ方": "100%を超えた" if lo > 100 else "買えば減る" if hi < 100 else "どちらとも言えない"}
    return R


if __name__ == "__main__":
    if ARGS[0] == "freeze":
        freeze(int(ARGS[1]))
    elif ARGS[0] == "check":
        check(ARGS[1])
    else:
        open_years(int(ARGS[1]), ARGS[2], [int(y) for y in ARGS[3:]])
