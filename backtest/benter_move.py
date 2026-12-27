# -*- coding: utf-8 -*-
"""オッズの動きを足して、合成（段階3）から買い目（段階6）までをやり直す。決まりは PREREG_benter_move_20261227.md。
使い方: python backtest/benter_move.py table オッズ時系列.txt.gz   # 30分前・5分前のオッズを、10分前の表と同じ並びで残す（2022年まで）
        python backtest/benter_move.py run 候補名                  # 形を選ぶ → 1回だけ判定。結果は benter_move.json
        python backtest/benter_move.py pay 候補名                  # 勝率は動きなしに戻し、配当の予測だけを足す（決まりは PREREG_benter_pay_20261227.md）。結果は benter_pay.json
"""
import gzip
import json
import os
import sys

import numpy as np

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = ["x"]
import benter_judge as J   # noqa: E402
import benter_s2 as S2     # noqa: E402
import benter_s3 as S3     # noqa: E402
import benter_s456 as B    # noqa: E402
import jra_matrix as JM    # noqa: E402

WORK = S2.WORK
# 動きの項。d = 動き（プラスなら売れてきた）、x = ln q
MOVE = {
    "a1": lambda d, x: (d,),
    "a2": lambda d, x: (d, d * x),
    "a3": lambda d, x: (np.maximum(d, 0), np.minimum(d, 0)),
}
# 確定オッズ ÷ 決める時のオッズ の説明に使う値。c = ln p − ln q（オッズとの意見の違い）
PAY = {
    "b1": lambda d, x, c: (np.ones(len(d)),),
    "b2": lambda d, x, c: (np.ones(len(d)), d, x),
    "b3": lambda d, x, c: (np.ones(len(d)), d, x, c),
    "b4": lambda d, x, c: (np.ones(len(d)), d, x, c, x ** 2),
}


def table(path):
    """benter_mkt.npz と同じ行に、30分前・5分前の単勝オッズを付ける（無ければ 0）"""
    M = np.load(os.path.join(WORK, "benter_mkt.npz"))
    pos = {k: i for i, k in enumerate(zip(M["rid"].tolist(), M["num"].tolist()))}
    out = {"T30": np.zeros(len(pos)), "T05": np.zeros(len(pos)), "T10": np.zeros(len(pos))}
    with gzip.open(path, "rt", encoding="ascii", errors="replace") as f:
        for line in f:
            if len(line) > 260 and line[15:19] <= "2022" and line[:3] in out:
                rid, tag, d = JM.ts_odds(line)
                for u, o in d.items():
                    i = pos.get((int(rid), u))
                    if i is not None:
                        out[tag][i] = o
    assert (out["T10"] == M["o10"]).all(), "10分前の表と合わない"
    np.savez(os.path.join(WORK, "benter_move.npz"), rid=M["rid"], num=M["num"], o30=out["T30"], o5=out["T05"])
    y = M["day"] // 10000
    for k in ("T30", "T05"):
        print(k, "オッズの無い馬", {int(v): int((out[k][y == v] == 0).sum()) for v in np.unique(y)}, "全部で", len(y))


def share(o, st, r):
    """オッズの逆数を、オッズのある馬だけでレース内の合計1にして ln を取る。無い馬は nan"""
    q = np.where(o > 0, 1 / np.where(o > 0, o, 1), 0)
    q = q / np.add.reduceat(q, st)[r]
    return np.log(np.where(o > 0, q, np.nan))


def market(name, now="o10"):
    """表に、決める時のオッズ now・その ln q・30分前からの動き d を付ける"""
    M = S3.load(name)
    X = np.load(os.path.join(WORK, "benter_move.npz"))
    assert (X["rid"] == M["rid"]).all() and (X["num"] == M["num"]).all()
    st, r = J.seg(M["rid"])
    M["now"] = M["o10"] if now == "o10" else X[now]
    if (M["now"] <= 0).any():                          # 5分前の発表に無い馬は、10分前の値で補う
        M["now"] = np.where(M["now"] > 0, M["now"], M["o10"])
    M["lnq"] = share(M["now"], st, r)
    M["d"] = np.nan_to_num(M["lnq"] - share(X["o30"], st, r))
    return M


def cols(M, a, f=True):
    """合成の特徴。a=None なら動きなし、f=False ならオッズだけ"""
    return ([M["lnf"]] if f else []) + [M["lnq"]] + (list(MOVE[a](M["d"], M["lnq"])) if a else [])


def choose_move(M):
    """2016〜2018年。1年を抜いて残りで当て、抜いた年で採点"""
    yr, got = M["day"] // 10000, {}
    for a in (None, *MOVE):
        Z, L = np.column_stack(cols(M, a)), []
        for Y in (2016, 2017, 2018):
            i, o = (yr <= 2018) & (yr != Y), yr == Y
            w = S3.Fit(Z[i], M["rk"][i], M["rid"][i], M["day"][i]).solve()
            L.append(B.loss(M, S3.predict(Z[o], w, M["rid"][o]), o))
        got[a or "動きなし"] = [float(np.concatenate(L).mean()), Z.shape[1]]
    best = min(got[a][0] for a in MOVE)
    pick = min((a for a in MOVE if got[a][0] < best + 1e-4), key=lambda a: got[a][1])
    return pick, {k: round(v[0], 5) for k, v in got.items()} | {"選んだ形": pick}


def winners(M):
    """勝ち馬が1頭だけのレースの勝ち馬"""
    st, r = J.seg(M["rid"])
    w = M["rk"] == 1
    return w & (np.add.reduceat(w.astype(int), st) == 1)[r]


def pay_cols(M, b):
    return np.column_stack(PAY[b](M["d"], M["lnq"], np.log(np.where(M["p"] > 0, M["p"], 1)) - M["lnq"]))


def choose_pay(M):
    """2017年と2018年の片方の勝ち馬で当て、もう片方の勝ち馬で採点"""
    yr, w, got = M["day"] // 10000, winners(M), {}
    y = np.log(M["ofin"] / M["now"])
    for b in PAY:
        X, e = pay_cols(M, b), []
        for i, o in ((2017, 2018), (2018, 2017)):
            i, o = w & (yr == i), w & (yr == o)
            e.append((y[o] - X[o] @ np.linalg.lstsq(X[i], y[i], rcond=None)[0]) ** 2)
        got[b] = [float(np.concatenate(e).mean()), X.shape[1]]
    zero = float((y[w & (yr >= 2017) & (yr <= 2018)] ** 2).mean())
    best = min(v[0] for v in got.values())
    pick = min((b for b in PAY if got[b][0] < best * 1.01), key=lambda b: got[b][1])
    return pick, {"比=1": round(zero, 5)} | {k: round(v[0], 5) for k, v in got.items()} | {"選んだ形": pick}


def pay(M, b):
    """年 Y の「当たった時の確定 ÷ 決める時」を、2017〜(Y−1)年の勝ち馬だけで当てて予測する。[比, lnの予測, 係数]"""
    yr, w = M["day"] // 10000, winners(M)
    X, y = pay_cols(M, b), np.log(M["ofin"] / M["now"])
    ratio, ln, W = np.full(len(yr), np.nan), np.full(len(yr), np.nan), {}
    for Y in B.ALL[1:]:
        i, o = w & (yr >= 2017) & (yr < Y), yr == Y
        c = np.linalg.lstsq(X[i], y[i], rcond=None)[0]
        ln[o] = X[o] @ c
        ratio[o] = np.exp(ln[o]) * np.exp(y[i] - X[i] @ c).mean()
        W[Y] = [round(float(v), 4) for v in c]
    return ratio, ln, W


def combine(M, a, f=True):
    Z = np.column_stack(cols(M, a, f))
    return B.walk(M, lambda k: Z[k], B.ALL, 2016)


def bend(M, p):
    """前回と同じ補正（a・ln p ＋ b・(ln p)²）。2017年はそのまま"""
    yr = M["day"] // 10000
    lp = np.log(np.where(yr >= 2017, p, 1))
    q, W = B.walk(M, lambda k: np.column_stack((lp[k], lp[k] ** 2)), B.ALL[1:], 2017)
    return np.where(yr == 2017, p, q), W


def picks(M, name_a, b, bent=True):
    """買うと決めるところまで。M["p"]・比・買うかどうかのオッズを入れて返す（決めた後のオッズは、前の年の勝ち馬の分しか使わない）"""
    M = dict(M)
    p, _ = combine(M, name_a)
    M["p"] = bend(M, p)[0] if bent else p
    if b:
        b = choose_pay(M)[0] if b == "選ぶ" else b
        M["use"] = M["now"] * pay(M, b)[0]
    else:
        M["use"] = M["now"]
    return M


def buying(name, M, t, base, boot, save):
    """段階6。配当の比の形を選び、前の年の勝ち馬で当て、前回の買い方と並べて判定する"""
    yr = M["day"] // 10000
    te = yr >= 2019
    b, tab = choose_pay(M)
    save("イの選び方（2017〜2018年の勝ち馬）", tab)
    ratio, ln, W = pay(M, b)
    w = winners(M) & te
    y = np.log(M["ofin"][w] / M["now"][w])
    e = J.Boot(M["day"][w]).ci((y - ln[w]) ** 2 - y ** 2)
    good = bool(e[2] < 0)
    last = picks(market(name), None, None)
    s60, g0 = B.stage6(last, t, base, boot)

    def six(M, odds, first):
        s, g = B.stage6(M, t, base, boot, odds, first)
        q = [100 * (boot.w @ np.bincount(boot.i, x["払戻"] / 100)) / (boot.w @ np.bincount(boot.i, x["点"])) for x in (g, g0)]
        s["前回の買い方との差"] = [round(float(v), 2) for v in (s["均等買い"]["回収率"][0] - s60["均等買い"]["回収率"][0], *np.percentile(q[0] - q[1], [2.5, 97.5]))]
        k = g["買"]
        s["買った馬"] = {"期待値の平均": round(float(100 * (M["p"] * odds)[te][k].mean()), 1), "予測の勝率": round(float(100 * M["p"][te][k].mean()), 2), "実際の勝率": round(float(100 * (t.rk[k] == 1).mean()), 2)}
        h = k & winners(M)[te]                          # 買って当たった馬の、確定 ÷ 決める時
        s["買って当たった馬の比"] = {"予測の平均": round(float((odds / M["now"])[te][h].mean()), 3), "実際の平均": round(float((M["ofin"] / M["now"])[te][h].mean()), 3)}
        lo, hi = s["均等買い"]["回収率"][1:]
        s["100%との比べ方"] = "100%を超えた" if lo > 100 else "買えば減る" if hi < 100 else "どちらとも言えない"
        return s
    s6 = {"配当の比の係数": W, "勝ち馬の ln(確定÷決める時)［実際の平均・予測の平均・比=1の誤差・予測の誤差］": [round(float(v), 4) for v in (y.mean(), ln[w].mean(), (y ** 2).mean(), ((y - ln[w]) ** 2).mean())],
          "配当の予測の二乗誤差の差（比=1と）": [round(float(v), 5) for v in e], "イ": "採用" if good else "捨てた", "前回の買い方": {k: s60["均等買い"][k] for k in ("購入レース", "点数", "的中", "回収率", "年ごと［点数・回収率］")}}
    s6 |= six(M, M["now"] * ratio if good else M["now"], 2018 if good else 2017)
    save("段階6", s6)
    return s60, six


def main(only_pay=False):
    name, res = ARGS[1], {"候補": ARGS[1]}
    out = os.path.join(HERE, "store", "discovery", "benter_pay.json" if only_pay else "benter_move.json")

    def save(key, val):
        res[key] = val
        print(key, json.dumps(val, ensure_ascii=False, indent=1), flush=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
    M = market(name)
    yr = M["day"] // 10000
    te = yr >= 2019
    R = np.load(os.path.join(WORK, "benter_real.npz"))
    t = J.Truth(*[R[k] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q")])
    assert (M["rid"][te] == t.rid).all() and (M["num"][te] == t.num).all()
    s_ = J.seg(t.rid)[0]
    boot, ry = J.Boot(t.day[s_]), t.day[s_] // 10000
    if only_pay:                                       # p は前に合格したもののまま
        buying(name, picks(M, None, None), t, R["base"], boot, save)
        return

    def diff(M, a, b):
        e = B.loss(M, a[te], te) - B.loss(M, b[te], te)
        return [round(float(v), 5) for v in boot.ci(e)], {int(Y): round(float(e[ry == Y].mean()), 5) for Y in S3.YEARS}

    def step3(M, a):
        p, W = combine(M, a)
        q, _ = combine(M, a, False)
        S = dict(M)
        for i, c in enumerate(cols(M, a)):
            S[f"z{i}"] = c
        ci = S3.walk(S, [f"z{i}" for i in range(len(cols(M, a)))], boot=True)[1]
        st, r = J.seg(M["rid"])
        S["lnf"] = M["lnf"][np.lexsort((np.random.default_rng(77).random(len(r)), r))]
        p0, _ = combine(S, a)
        old, _ = combine(M, None)
        lone = np.exp(M["lnq"])
        v = {"係数［95%］（ln f・ln q・動きの項）": ci, "損失": {k: round(float(B.loss(M, x[te], te).mean()), 4) for k, x in (("合成", p), ("オッズだけ", q), ("動きなしの合成", old), ("q", lone))}}
        for k, x, y in (("オッズだけとの差", p, q), ("f を並べ替えた時の差", p0, q), ("q との差", p, lone), ("動きなしの合成との差", p, old)):
            v[k], v[k + "・年ごと"] = diff(M, x, y)
        v["完了条件"] = {"1 αの下限が0より上": all(w[0][1] > 0 for w in ci.values()), "2 オッズだけより良い": v["オッズだけとの差"][2] < 0,
                     "3 並べ替えると改善が消える": v["f を並べ替えた時の差"][2] >= 0, "4 混入の疑いなし": v["q との差"][0] > -0.10, "5 動きを足して良くなった": v["動きなしの合成との差"][2] < 0}
        return p, old, v
    a, tab = choose_move(M)
    save("アの選び方（2016〜2018年）", tab)
    p, old, s3 = step3(M, a)
    save("段階3", s3)
    ok = list(s3["完了条件"].values())
    if not all(ok[:4]):
        print("段階3 未達。止まる")
        return
    keep = a if ok[4] else None
    # ---- 段階4
    cur = p if keep else old
    M["p"], W = bend(M, cur)
    d = diff(M, M["p"], cur)
    good = d[0][2] < 0 and all(B.rising("A", w) for w in W.values())
    if not good:
        M["p"] = cur
    F = S3.Fit(np.log(M["p"][te])[:, None], M["rk"][te], M["rid"][te], M["day"][te])
    x, bs = F.boot()
    dc = B.deciles(M["p"][te], (M["rk"][te] == 1).astype(float), M["day"][te])
    s4 = {"動き": keep or "捨てた", "補正の係数": W, "補正の差": d[0], "補正": "採用" if good else "捨てた", "較正の傾き": [round(float(v), 4) for v in (x[0], *np.percentile(bs[:, 0], [2.5, 97.5]))],
          "10等分［予測・実績・下限・上限・入ったか］": dc, "前回のpとの差": diff(M, M["p"], bend(M, old)[0])}
    s4["完了条件"] = {"傾き 0.95〜1.05": bool(0.95 <= x[0] <= 1.05), "8つ以上": int(sum(v[4] for v in dc))}
    save("段階4", s4)
    if not (s4["完了条件"]["傾き 0.95〜1.05"] and s4["完了条件"]["8つ以上"] >= 8):
        print("段階4 未達。止まる")
        return
    s5, ok5 = B.stage5(M)
    save("段階5", s5)
    if not ok5:
        print("段階5 未達。止まる")
        return
    # ---- 段階6
    s60, six = buying(name, M, t, R["base"], boot, save)
    # ---- 参考（合否にも採用にも使わない）
    ref = {"前回": {k: s60["均等買い"][k] for k in ("点数", "回収率", "年ごと［点数・回収率］")}}
    for k, x, first in (("アだけ", picks(market(name), a, None), 2017), ("イだけ", picks(market(name), None, "選ぶ"), 2018)):
        s = six(x, x["use"], first)
        ref[k] = {"点数": s["均等買い"]["点数"], "回収率": s["均等買い"]["回収率"], "前回との差": s["前回の買い方との差"]}
    M5 = market(name, "o5")
    _, _, v = step3(M5, a)
    x = picks(M5, a, "選ぶ")
    s = six(x, x["use"], 2018)
    ref["5分前に決める"] = {"段階3": {k: v[k] for k in ("損失", "オッズだけとの差", "オッズだけとの差・年ごと", "動きなしの合成との差")}, "段階6": s}
    save("参考", ref)


if __name__ == "__main__":
    table(ARGS[1]) if ARGS[0] == "table" else main(ARGS[0] == "pay")
