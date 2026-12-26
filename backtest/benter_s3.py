# -*- coding: utf-8 -*-
"""Benter型移行 段階3: オッズを使わない f と、10分前オッズの市場確率 q の合成。決まりは PREREG_benter_s3_20261227.md。
使い方: python backtest/benter_s3.py table オッズ時系列.txt   # 2016〜2022年の表を作る（2023年以降の行は読み飛ばす）
        python backtest/benter_s3.py fit 候補名 [印]          # 例: S+G1+G2（benter_f_候補名.npz を使う）。印を付けると、結果を benter_s3_印.json に分けて残す
"""
import concurrent.futures as cf
import json
import os
import sys

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benter_judge as J   # noqa: E402
import benter_s2 as S2     # noqa: E402
import jra_matrix as JM    # noqa: E402

WORK = S2.WORK
YEARS = (2019, 2020, 2021, 2022)


def table(path):
    """平地・全馬に10分前と確定のオッズがあり、勝ち馬のいるレース。[rid, num, day, rk, o10, ofin]"""
    od = {}
    with open(path, encoding="ascii", errors="replace") as f:
        for line in f:
            if len(line) > 260 and line[15:19] <= "2022" and line[:3] in ("T10", "FIN"):
                rid, tag, d = JM.ts_odds(line)
                od.setdefault(int(rid), {})[tag] = d
    D = S2.table()
    n, day, rid, num, rk = (D[k] for k in ("n", "day", "rid", "num", "rk"))
    sf = np.load(os.path.join(WORK, "benter_feats.npz"))["sf"]
    st = np.concatenate([[0], np.cumsum(n)[:-1]])
    out, why = [], {"障害": 0, "オッズの欠け": 0, "勝ち馬なし": 0}
    for i in np.flatnonzero(day // 10000 >= 2016):
        v = slice(st[i], st[i] + n[i])
        if not sf[st[i]] < 2:
            why["障害"] += 1
            continue
        o = od.get(int(rid[i]), {})
        a = np.array([[(o.get(t) or {}).get(int(u), 0) for t in ("T10", "FIN")] for u in num[v]])
        if not (a > 0).all():
            why["オッズの欠け"] += 1
            continue
        if not (rk[v] == 1).any():
            why["勝ち馬なし"] += 1
            continue
        out.append(np.column_stack([np.full(n[i], rid[i]), num[v], np.full(n[i], day[i]), rk[v], a]))
    A = np.vstack(out)
    A = A[np.lexsort((A[:, 1], A[:, 0]))]
    np.savez(os.path.join(WORK, "benter_mkt.npz"), rid=A[:, 0].astype(np.int64), num=A[:, 1].astype(np.int64), day=A[:, 2].astype(np.int64), rk=A[:, 3].astype(np.int64),
             o10=A[:, 4], ofin=A[:, 5])
    y = A[np.r_[True, A[1:, 0] != A[:-1, 0]], 2] // 10000
    print("レース", dict(zip(*[x.tolist() for x in np.unique(y.astype(int), return_counts=True)])), "外した", why)


class Fit:
    """特徴（1行=1頭・レース内で足し引きしても変わらない）に重みをかけた softmax。勝ち馬の対数損失で当てる"""

    def __init__(self, Z, rk, rid, day):
        self.Z, self.st, self.r = Z, *J.seg(rid)
        w = rk == 1
        self.y = w / np.add.reduceat(w.astype(float), self.st)[self.r]          # 同着は平均
        self.d = np.unique(day[self.st], return_inverse=True)[1]

    def step(self, b, wt):
        """重み b での、1頭ごとの傾きと曲がり具合（ニュートン法の材料）"""
        p = S2.softmax(self.Z @ b, self.st, self.r)
        g = np.add.reduceat((p - self.y)[:, None] * self.Z, self.st, axis=0)
        m = np.add.reduceat(p[:, None] * self.Z, self.st, axis=0)
        c = self.Z - m[self.r]
        H = (c * (p * wt[self.r])[:, None]).T @ c
        return wt @ g, H

    def solve(self, wt=None, x0=None):
        """凸なので答えは1つ。ニュートン法で、動く幅が 1e-9 を切るまで"""
        wt = np.ones(len(self.st)) if wt is None else wt
        x = np.full(self.Z.shape[1], 0.5) if x0 is None else x0.copy()
        for _ in range(50):
            g, H = self.step(x, wt)
            d = np.linalg.solve(H, g)
            d *= min(1, 1 / max(np.abs(d).max(), 1e-300))
            x = x - d
            if np.abs(d).max() < 1e-9:
                return x
        raise RuntimeError("当てはめが終わらない")

    def boot(self, n=1000, seed=J.SEED):
        x = self.solve()
        k = self.d.max() + 1
        c = np.random.default_rng(seed).multinomial(k, np.full(k, 1 / k), n)
        return x, np.array([self.solve(w[self.d].astype(float), x) for w in c])


def predict(Z, b, rid):
    st, r = J.seg(rid)
    return S2.softmax(Z @ b, st, r)


def load(name):
    """表と、期間外の ln f（レース内の並びは表と同じ）"""
    M = {k: v for k, v in np.load(os.path.join(WORK, "benter_mkt.npz")).items()}
    D = np.load(os.path.join(WORK, f"benter_f_{name}.npz"))
    o = np.lexsort((D["num"], D["rid"]))
    rid, num, z = (D[k][o] for k in ("rid", "num", "z"))
    k = np.isin(rid, M["rid"])
    assert (rid[k] == M["rid"]).all() and (num[k] == M["num"]).all() and np.isfinite(z[k]).all(), "行の並びが合わない"
    st, r = J.seg(M["rid"])
    M["lnf"] = np.log(S2.softmax(z[k], st, r))
    q = 1 / M["o10"]
    M["lnq"] = np.log(q / np.add.reduceat(q, st)[r])
    return M


def _one(job):
    Z, rk, rid, day, boot = job
    F = Fit(Z, rk, rid, day)
    return F.boot() if boot else (F.solve(), None)


def walk(M, cols, boot=False):
    """年ごとに、それより前の年だけで当てて予測する"""
    Z = np.column_stack([M[c] for c in cols])
    yr = M["day"] // 10000
    jobs = [(Z[yr < Y], M["rk"][yr < Y], M["rid"][yr < Y], M["day"][yr < Y], boot) for Y in YEARS]
    if boot:
        with cf.ProcessPoolExecutor(4) as ex:
            got = list(ex.map(_one, jobs))
    else:
        got = [_one(j) for j in jobs]
    p, W = np.full(len(yr), np.nan), {}
    for Y, (x, B) in zip(YEARS, got):
        W[Y] = [round(float(v), 4) for v in x] if B is None else [[round(float(v), 4) for v in (x[j], *np.percentile(B[:, j], [2.5, 97.5]))] for j in range(len(cols))]
        p[yr == Y] = predict(Z[yr == Y], x, M["rid"][yr == Y])
    return p, W


def fit(name, tag=""):
    M = load(name)
    R = np.load(os.path.join(WORK, "benter_real.npz"))
    t = J.Truth(*[R[k] for k in ("rid", "num", "day", "rk", "tan", "fuku", "q")])
    te = np.isin(M["rid"], t.rid) & (M["day"] // 10000 >= 2019)
    assert (M["rid"][te] == t.rid).all() and (M["num"][te] == t.num).all() and np.allclose(M["o10"][te], R["o10"]), "採点の表と合わない"
    boot = J.Boot(t.day[J.seg(t.rid)[0]])
    pc, wc = walk(M, ["lnf", "lnq"], boot=True)
    pb, wb = walk(M, ["lnq"])
    st, r = J.seg(M["rid"])
    M["lnf0"] = M["lnf"][np.lexsort((np.random.default_rng(77).random(len(r)), r))]
    p0, w0 = walk(M, ["lnf0", "lnq"])
    rid, num, pf, _ = S2.prob(name)

    def P(p, odds=True):
        x = S2.as_pred(M["rid"][te], M["num"][te], p[te], t)
        x.odds = odds
        return x
    C = {"現行": S2.as_pred(t.rid, t.num, R["base"], t), "f": S2.as_pred(rid, num, pf, t), "q": S2.as_pred(t.rid, t.num, t.q, t), "q^β": P(pb), "合成": P(pc), "合成（f を並べ替え）": P(p0)}
    yr = t.day[J.seg(t.rid)[0]] // 10000
    res = {"候補": name, "レース": int(len(yr)), "α・β［95%］": wc, "β だけ": wb, "並べ替えた時の α・β": w0, "損失・単・複・3着内": {}, "判定": {}}
    ls = {}
    for k, x in C.items():
        a = J.aligned(x, t)
        assert not isinstance(a, str), a
        ls[k], m = J.win_loss(a[0], t), a[1]
        res["損失・単・複・3着内"][k] = [round(v, 4) for v in boot.ci(ls[k])] + [round(float(v), 2) for v in (t.tan[m].mean(), t.fuku[m].mean(), 100 * (t.rk[m] <= 3).mean())]
        print(k, res["損失・単・複・3着内"][k])
    for b in ("q^β", "q", "f", "現行"):
        for c in ("合成", "合成（f を並べ替え）") if b == "q^β" else ("合成",):
            v = J.judge(C[b], C[c], t, boot, roi=False)
            e = ls[c] - ls[b]
            res["判定"][f"{c} 対 {b}"] = {"差": [round(x, 4) for x in v.detail["損失の差"]], "年ごと": [round(float(e[yr == y].mean()), 4) for y in YEARS], "警告": [w for w in v.warn if "混入" in w]}
            print(f"{c} 対 {b}", res["判定"][f"{c} 対 {b}"])
    ok = {"1 αの下限が0より上（4期間とも）": all(w[0][1] > 0 for w in wc.values()), "2 q^β より良い": res["判定"]["合成 対 q^β"]["差"][2] < 0,
          "3 並べ替えると改善が消える": res["判定"]["合成（f を並べ替え） 対 q^β"]["差"][2] >= 0, "4 混入の疑いなし": not res["判定"]["合成 対 q"]["警告"]}
    res["完了条件"] = ok
    print(wc, ok)
    np.savez(os.path.join(WORK, "benter_p3.npz"), **{k: M[k] for k in ("rid", "num", "day", "rk", "o10", "ofin", "lnf", "lnq")}, p=pc)
    with open(os.path.join(HERE, "store", "discovery", f"benter_s3{tag and '_' + tag}.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    {"table": table, "fit": fit}[ARGS[0]](*ARGS[1:])
