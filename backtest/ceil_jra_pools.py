# -*- coding: utf-8 -*-
"""中央: 3連単などのオッズで読んで単勝・複勝を買う天井。決まりは PREREG_jra_pools_20261226.md。出すのは集計だけ。
使い方: python backtest/ceil_jra_pools.py race_2025.txt race_2026.txt（.zst があればそちらを読む）
"""
import json
import os
import sys

import numpy as np
from scipy.optimize import minimize

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_jra_dataset as BD   # noqa: E402
import jra_zst as Z              # noqa: E402

# 券種: (始まり, 件数, 組の桁, オッズの桁, 1件の長さ)
LAY = {b"O2": (40, 153, 4, 6, 13), b"O3": (40, 153, 4, 5, 17), b"O4": (40, 306, 4, 6, 13),
       b"O5": (40, 816, 6, 6, 15), b"O6": (40, 4896, 6, 7, 17)}
LEN = {b"O2": 2042, b"O3": 2654, b"O4": 4031, b"O5": 12293, b"O6": 83285}
LINES = (1.00, 1.05, 1.10, 1.20)


def combos(rec, t):
    """(馬番の組 [件, 頭], 1÷オッズ)。買えない組（0や記号）は落とす"""
    s, c, kd, od, ln = LAY[t]
    a = np.frombuffer(rec[s:s + c * ln], np.uint8).reshape(c, ln).astype(np.int64) - 48
    a = a[((a[:, :kd + od] >= 0) & (a[:, :kd + od] <= 9)).all(1)]
    k = a[:, :kd].reshape(len(a), -1, 2) @ [10, 1]
    o = a[:, kd:kd + od] @ (10 ** np.arange(od - 1, -1, -1))
    ok = (o > 0) & (k > 0).all(1)
    return k[ok], 10.0 / o[ok]


def share(k, w, cols, nums):
    v = np.zeros(100)
    for c in cols:
        np.add.at(v, k[:, c], w)
    v = v[nums]
    return v / v.sum() if v.sum() > 0 else v


def read(paths):
    R = {}
    for p in paths:
        with Z.open_bin(p) as f:
            for x in f:
                t = x[:2]
                if t in (b"RA", b"SE", b"HR", b"O1") or t in LAY:
                    x = x.rstrip(b"\r\n")
                    if t in LAY and len(x) + 2 != LEN[t]:
                        raise SystemExit(f"{t} の長さが違う: {len(x) + 2}")
                    d = R.setdefault(bytes(x[BD.S_KEY]), {})
                    key = (t, x[BD.S_UMA]) if t == b"SE" else t
                    if key not in d or x[3:11] >= d[key][3:11]:
                        d[key] = x
    return R


def build(R):
    F, meta, skip = [], [], {}
    for key in sorted(R):
        d = R[key]
        why = next((t.decode() for t in (b"RA", b"HR", b"O1", *LAY) if t not in d), None)
        if not key[:16].isdigit() or not 1 <= int(key[8:10]) <= 10:
            why = "中央以外"
        elif not why and d[b"RA"][705:707][:1] == b"5":
            why = "障害"
        if why:
            skip[why] = skip.get(why, 0) + 1
            continue
        o1 = d[b"O1"]
        win, plc = {}, {}
        for i in range(28):
            q = o1[43 + 8 * i:43 + 8 * i + 6]
            if q.isdigit() and int(q[2:]) > 0 and int(q[:2]) > 0:
                win[int(q[:2])] = int(q[2:]) / 10
            q = o1[267 + 12 * i:267 + 12 * i + 6]
            if q.isdigit() and int(q[2:]) > 0 and int(q[:2]) > 0:
                plc[int(q[:2])] = int(q[2:]) / 10
        nums = np.array(sorted(set(win) & set(plc)))
        tan, fuku = BD.blocks(d[b"HR"], *BD.H_TAN), BD.blocks(d[b"HR"], *BD.H_FUKU)
        if len(nums) < 5 or not tan or not fuku:
            skip["頭数・払戻"] = skip.get("頭数・払戻", 0) + 1
            continue
        C = {t: combos(d[t], t) for t in LAY}
        cols = [1 / np.array([win[n] for n in nums]), 1 / np.array([plc[n] for n in nums]),
                share(*C[b"O4"], [0], nums), share(*C[b"O6"], [0], nums), share(*C[b"O2"], [0, 1], nums),
                share(*C[b"O3"], [0, 1], nums), share(*C[b"O5"], [0, 1, 2], nums), share(*C[b"O6"], [0, 1, 2], nums)]
        f = np.array(cols).T
        if (f <= 0).any():
            skip["買えない組だけの馬"] = skip.get("買えない組だけの馬", 0) + 1
            continue
        f = np.log(f / f.sum(0))
        fin = np.array([BD.finish(d[(b"SE", b"%02d" % n)]) or 0 if (b"SE", b"%02d" % n) in d else 0 for n in nums])
        r = len(meta)
        F.append(np.column_stack([np.full(len(nums), r), nums, fin, [win[n] for n in nums], [plc[n] for n in nums],
                                  [tan.get(str(n), 0) for n in nums], [fuku.get(str(n), 0) for n in nums], f]))
        meta.append(int(key[:8]))
    return np.vstack(F), np.array(meta), skip


def best(pick, pay, ev):
    out = {}
    for t in LINES:
        m = pick & (ev >= t)
        out[t] = (pay[m].mean() if m.any() else float("nan"), int(m.sum()))
    return out


def top(o):
    v = [r for r, c in o.values() if c >= 200]
    return max(v) if v else 0.0


def main():
    A, day, skip = build(read(sys.argv[1:]))
    race = A[:, 0].astype(int)
    fin, ow, op, pw, pp, X = A[:, 2], A[:, 3], A[:, 4], A[:, 5], A[:, 6], A[:, 7:]
    n = np.bincount(race)
    st = np.concatenate([[0], np.cumsum(n)[:-1]])
    days = np.unique(day)
    half = (np.searchsorted(days, day) % 2)[race]
    print(f"{len(n):,}レース {len(race):,}頭 {day.min()}〜{day.max()} {len(days)}日 除外 {skip}")
    w = (pw > 0).astype(float)
    w /= np.maximum(np.add.reduceat(w, st), 1)[race]
    y3 = (pp > 0).astype(float)
    # 整合の確認: 勝ち馬の払戻÷100 と確定オッズ
    g = (pw > 0) & (fin == 1)
    print("確認 勝ち馬の払戻と確定単勝オッズの一致", round(float(np.mean(np.abs(pw[g] / 100 - ow[g]) < 0.051)), 4), "全馬 単勝", round(pw.mean(), 1), "複勝", round(pp.mean(), 1))

    def fit_win(Z_, tr):
        r = race[tr]
        s = np.flatnonzero(np.r_[True, r[1:] != r[:-1]])
        idx = np.cumsum(np.r_[True, r[1:] != r[:-1]]) - 1
        z, ww = Z_[tr], w[tr]

        def f(b):
            u = z @ b
            u -= np.maximum.reduceat(u, s)[idx]
            e = np.exp(u)
            p = e / np.add.reduceat(e, s)[idx]
            return -(ww * np.log(np.maximum(p, 1e-300))).sum() / len(s), -(z * (ww - p)[:, None]).sum(0) / len(s)
        b0 = np.zeros(z.shape[1])
        b0[0] = 1
        return minimize(f, b0, jac=True, method="L-BFGS-B").x

    def prob_win(Z_, b):
        u = Z_ @ b
        u -= np.maximum.reduceat(u, st)[race]
        e = np.exp(u)
        return e / np.add.reduceat(e, st)[race]

    def fit_plc(Z_, tr):
        z = np.column_stack([np.ones(tr.sum()), np.log(n[race[tr]]), Z_[tr]])
        yy = y3[tr]

        def f(b):
            u = z @ b
            return np.mean(np.logaddexp(0, u) - yy * u), z.T @ (1 / (1 + np.exp(-u)) - yy) / len(yy)
        return minimize(f, np.zeros(z.shape[1]), jac=True, method="L-BFGS-B", options={"maxiter": 2000}).x

    def prob_plc(Z_, b):
        return 1 / (1 + np.exp(-(np.column_stack([np.ones(len(race)), np.log(n[race]), Z_]) @ b)))

    def cross(Z_, base):
        p, q = np.zeros(len(race)), np.zeros(len(race))
        for h in (0, 1):
            tr, te = half != h, half == h
            p[te] = prob_win(Z_, fit_win(Z_, tr))[te] if not base else prob_win(Z_[:, :1], fit_win(Z_[:, :1], tr))[te]
            zz = Z_[:, :2] if base else Z_
            q[te] = prob_plc(zz, fit_plc(zz, tr))[te]
        return p, q
    ll = lambda p: -(w * np.log(p)).sum() / len(n)                                       # noqa: E731
    lq = lambda q: -np.mean(y3 * np.log(q) + (1 - y3) * np.log(1 - q))                    # noqa: E731
    every = np.ones(len(race), bool)
    rng = np.random.default_rng(20261226)
    res = {"races": len(n), "days": len(days)}

    def show(nm, p, q):
        a, b = best(every, pw, p * ow), best(every, pp, q * op)
        for kind, o, ev, pay in (("単勝", a, p * ow, pw), ("複勝", b, q * op, pp)):
            for t, (r, c) in o.items():
                ci = ""
                if c >= 30:
                    m = ev >= t
                    di = np.searchsorted(days, day)[race[m]]
                    S, K = np.bincount(di, pay[m], len(days)), np.bincount(di, minlength=len(days))
                    B = rng.integers(0, len(days), (4000, len(days)))
                    lo, hi = np.percentile(S[B].sum(1) / np.maximum(K[B].sum(1), 1), [2.5, 97.5])
                    ci = f"[{lo:.1f}〜{hi:.1f}]"
                print(f"  {nm} {kind} 見込み{t:.2f}以上: {r:6.1f}% {ci} {c:,}点 的中{int((pay[ev >= t] > 0).sum())}")
                res[f"{nm}|{kind}|{t}"] = [None if r != r else round(r, 1), c]
        return top(a), top(b)
    p0, q0 = cross(X, True)
    p1, q1 = cross(X, False)
    print(f"読みのずれ 勝率: 単勝だけ {ll(p0):.5f} → 全券種 {ll(p1):.5f}（差 {ll(p1) - ll(p0):+.5f}） 3着内: {lq(q0):.5f} → {lq(q1):.5f}（差 {lq(q1) - lq(q0):+.5f}）")
    res["ll"] = [round(float(v), 5) for v in (ll(p0), ll(p1), lq(q0), lq(q1))]
    show("土台", p0, q0)
    real = show("全券種", p1, q1)
    # 参考: 当てはめずに3連単の1着側の支持率をそのまま勝率とみなす
    raw = np.exp(X[:, 3])
    show("3連単そのまま", raw, q1)
    # 後付けの参考（1回目を見たあとに追加）: 大穴を除く
    for cap in (50, 20, 10):
        for nm, p, q in (("土台", p0, q0), ("全券種", p1, q1)):
            for kind, ev, pay in (("単勝", p * ow, pw), ("複勝", q * op, pp)):
                o = best(ow <= cap, pay, ev)
                print(f"  参考 単勝{cap}倍以下 {nm} {kind} " + " / ".join(f"{t:.2f}: {r:.1f}%({c:,}点)" for t, (r, c) in o.items()))
                res[f"参考{cap}倍以下|{nm}|{kind}"] = {str(t): [None if r != r else round(r, 1), c] for t, (r, c) in o.items()}
    # 偽物
    D = np.column_stack([np.ones(len(race)), X[:, :2], X[:, :2] ** 2])
    G = D @ np.linalg.lstsq(D, X[:, 2:], rcond=None)[0]
    E = X[:, 2:] - G
    fake = []
    for _ in range(20):
        o = np.lexsort((rng.random(len(race)), race))
        Z_ = np.column_stack([X[:, :2], G + E[o]])
        p, q = cross(Z_, False)
        fake.append((top(best(every, pw, p * ow)), top(best(every, pp, q * op))))
    fake = np.array(fake)
    print("200点以上の最高の線 本物 単勝%.1f 複勝%.1f / 偽物20回の最高 単勝%.1f 複勝%.1f（中央値 %.1f %.1f）" % (*real, *fake.max(0), *np.median(fake, 0)))
    res["best"], res["fake_max"] = [round(v, 1) for v in real], [round(v, 1) for v in fake.max(0)]
    for i, k in enumerate(("単勝", "複勝")):
        print(k, "進める" if real[i] >= 100 and real[i] > fake[:, i].max() else "進めない")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "store", "discovery", "jra_pools_ceiling.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
