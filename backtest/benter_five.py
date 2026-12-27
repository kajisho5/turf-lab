# -*- coding: utf-8 -*-
"""固めたAIを、まだ開けていない期間で1回だけ並べる。決まりは PREREG_benter_five_20261227.md。
使い方: python backtest/benter_five.py build 初日 最後の日 --hist 前の日までの元データ --new あとから取ったぶん… --um 馬マスタ…   # 朝の条件の材料
        python backtest/benter_five.py check 初日 最後の日      # 成績を見ずに、件数と欠けだけを見る
        python backtest/benter_five.py open  初日 最後の日      # 1回だけ開ける（2回目は断る）
"""
import argparse
import collections
import concurrent.futures as cf
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np            # noqa: E402

import benter_live as L       # noqa: E402
import benter_record as R     # noqa: E402

FIRST = "20260713"                                                # この日より前は、もう開けてある
STORE = os.path.join(HERE, "store", "discovery")
OPENED = os.path.join(STORE, "benter_five_opened.json")
STOPPED = (b"4", b"5")                                            # 競走中止・失格


def home(lo, hi):
    d = os.path.join(HERE, "nardata", f"five_{lo}_{hi}")
    os.makedirs(d, exist_ok=True)
    return d


def merge(lo, hi, hist, new, d):
    """確定した中央の成績だけ。raw.txt はそのまま、rawall.txt は期間の中の競走中止・失格に「最下位」を入れたもの（31列を作るためだけに使う）"""
    ra, se = {}, collections.defaultdict(dict)
    for x in L.lines(new):
        if x[L.KIND] == b"7" and L.central(x) and x[11:19] <= hi.encode():
            if x[:2] == b"RA":
                ra[bytes(x[L.KEY])] = x
            else:
                se[bytes(x[L.KEY])][bytes(x[L.KETTO])] = x
    order, miss = {}, []
    with open(os.path.join(d, "raw.txt"), "wb") as a, open(os.path.join(d, "rawall.txt"), "wb") as b:
        def put(x, n=0):
            a.write(x)
            if x[:2] == b"SE" and x[334:336] == b"00" and x[331:332] in STOPPED and x[11:19] >= lo.encode():
                x = x[:334] + b"%02d" % n + x[336:]
            b.write(x)
        keep = collections.defaultdict(list)
        for x in L.lines(hist):
            if x[L.KIND] == b"7" and L.central(x) and x[11:19] <= hi.encode() and bytes(x[L.KEY]) not in se:
                if x[11:19] >= lo.encode():
                    keep[bytes(x[L.KEY])].append(x)
                else:
                    a.write(x)
                    b.write(x)
        for k, v in se.items():
            keep[k] = [ra[k]] * (k in ra) + list(v.values())
        for k in sorted(keep):
            hs = [x for x in keep[k] if x[:2] == b"SE" and (x[334:336] != b"00" or x[331:332] in STOPPED)]
            for x in keep[k]:
                put(x, len(hs))
            if k[:8] >= lo.encode():
                if len(hs) == len(keep[k]) or sum(x[334:336] != b"00" for x in hs) < 5:
                    miss.append(k.decode())
                    continue
                order[int((k[:10] + k[14:16]).decode())] = sorted(int(x[28:30]) for x in hs)
    return order, miss


def base(d, name, out):
    """build_jra_dataset.py をそのまま動かし、期間の中の31列だけを取り出す"""
    import subprocess

    import bt_train_ltr as T
    from benter_s0 import F31
    js = os.path.join(d, out + ".jsonl")
    env = {k: v for k, v in os.environ.items() if k not in ("JRA_STRICT", "JRA_EXTRA_DUMPS")} | {"JRA_DUMPS": os.path.join(d, name), "JRA_OUT": js}
    subprocess.run([sys.executable, os.path.join(HERE, "build_jra_dataset.py")], env=env, check=True, stdout=subprocess.DEVNULL)
    lo, hi, X = *os.path.basename(d).split("_")[1:], {}
    with open(js, encoding="utf-8") as f:
        for x in f:
            i = x.index('"d": "') + 6
            if lo <= x[i:i + 8] <= hi:
                rc = json.loads(x)
                for h in rc["h"]:
                    X[int(rc["rid"]), int(h["n"])] = [T.fval(h, rc, c) for c in F31]
    for s in ("", ".jockeys", ".trainers"):
        os.remove(js + s)
    return X


def late(d, um):
    """日曜の朝には土曜の結果が無い、という条件の材料"""
    import benter_feats2 as B
    import benter_feats4 as Q
    import benter_morning as M
    sys.stdout = open(os.devnull, "w")
    D, raw = np.load(os.path.join(d, "benter_x.npz")), os.path.join(d, "raw.txt")
    S = M.simple(D, raw, True)
    np.savez(os.path.join(d, "late.npz"), **B.build(D, raw, um, late=True), **Q.build(D, raw, late=True), **{c: S[c] for c in ("jkr", "trr", "btf")})


def build(lo, hi, hist, new, um):
    from benter_s0 import F31
    d = home(lo, hi)
    order, miss = merge(lo, hi, hist, new, d)
    print("材料を作れないレース（5頭未満・記録の欠け）", miss, flush=True)
    rid = sorted(order)
    np.savez(os.path.join(d, "benter_x.npz"), rid=np.array(rid), n=np.array([len(order[r]) for r in rid]), day=np.array([r // 10000 for r in rid]), num=np.array([u for r in rid for u in order[r]]))
    import jra_zst
    ums = os.path.join(d, "um.txt")
    with open(ums, "wb") as o:
        for p in um:
            with jra_zst.open_bin(p) as f:
                o.writelines(x for x in f if x[:2] == b"UM")
    with cf.ProcessPoolExecutor(2) as ex:                         # 一度に全部は動かさない（メモリ）
        a, g = ex.submit(base, d, "raw.txt", "a"), ex.submit(late, d, ums)
        X = a.result()
        b, c = ex.submit(base, d, "rawall.txt", "b"), None
        Y = b.result()
        c = ex.submit(L.times, d)
        ex.submit(L.feats1, d, c.result()).result()
        g.result()
    os.remove(os.path.join(d, "c.jsonl.cand"))
    keys = [(r, u) for r in rid for u in order[r]]
    fn = F31.index("fn")
    T = np.array([[*(X[k] if k in X else Y[k])[:fn], Y[k][fn], *(X[k] if k in X else Y[k])[fn + 1:]] for k in keys], np.float64)
    G, F = np.load(os.path.join(d, "late.npz")), np.load(os.path.join(d, "benter_feats.npz"))
    for c in ("jkr", "trr"):
        T[:, F31.index(c)] = G[c]
    np.savez(os.path.join(d, "all.npz"), X31=T, order=np.array(keys), stopped=np.array([k not in X for k in keys]),
             **{c: T[:, i].astype(np.float32) for i, c in enumerate(F31)}, **{c: G[c] if c == "btf" else F[c] for c in F.files}, **{c: G[c] for c in G.files if c not in ("jkr", "trr", "btf")})
    print(len(rid), "レース", len(keys), "頭", flush=True)


def load(lo, hi):
    A = np.load(os.path.join(home(lo, hi), "all.npz"))
    return {c: A[c] for c in A.files if c not in ("X31", "order", "stopped")}, A["X31"], [tuple(map(int, x)) for x in A["order"]], A["stopped"]


def check(lo, hi):
    """成績（着順・払戻）は出さない"""
    C, _, order, stopped = load(lo, hi)
    rid = np.array([r for r, _ in order])
    mon = rid // 1000000
    print("月 レース 頭 開催日", [(int(m), len(np.unique(rid[mon == m])), int((mon == m).sum()), len(np.unique(rid[mon == m] // 10000))) for m in np.unique(mon)])
    print("競走中止・失格", int(stopped.sum()), "血統の無い馬（平地）", int((np.isnan(C["h_age"]) & (C["sf"] < 2)).sum()))
    D = os.path.join(HERE, "nardata", "to2026")
    f1, f2, x = (np.load(os.path.join(D, p)) for p in ("benter_feats.npz", "benter_feats2.npz", "benter_x.npz"))
    from benter_s0 import F31
    day = np.repeat(x["day"], x["n"])
    a, b = (f"{int(v[:4]) - 1}{v[4:]}" for v in (lo, hi))          # 新馬戦の多い季節などがあるので、前の年の同じ時期と比べる
    k = (day >= int(a)) & (day <= int(b))
    M, _, _ = L.models()
    bad = {}
    for c in dict.fromkeys(c for names, _ in M.values() for c in names):
        old = x["X"][k, F31.index(c)] if c in F31 else f1[c][k] if c in f1.files else f2[c][k] if c in f2.files else None
        if old is not None:
            u, v = float(np.isnan(old).mean()), float(np.isnan(C[c]).mean())
            z = (np.nanmean(C[c]) - np.nanmean(old)) / max(np.nanstd(old), 1e-9) if u < 1 and v < 1 else 0
            if abs(u - v) > .03 or abs(z) > .3:
                bad[c] = [round(u, 3), round(v, 3), round(float(z), 2)]
    print(f"前の年の同じ時期（{int(a)}〜{int(b)}）と、欠けが3ポイント・平均が0.3標準偏差より違う列 ［前の欠け, 今の欠け, 平均のずれ］", bad)
    for k, (names, trees) in M.items():
        ok = all(hashlib.sha256(open(os.path.join(HERE, "nardata", "final", p), "rb").read()).hexdigest() == s for p, s in trees)
        print(k, len(names), "列", "木は固めた時と同じ" if ok else "木が違う")


def pairs(names):
    new = [k for k in names if k not in R.MAIN]
    return [(k, "いまのAI") for k in ["朝のAI", *new]] + [(k, "朝のAI") for k in new]


def stats(day, rk, tan, fuku, pop, P, st):
    """P は AI → 全部の馬の勝率。st はレースの始まりの行"""
    n = np.diff(np.r_[st, len(rk)])
    d = day[st]
    y = (rk == 1).astype(float)
    win = np.maximum(np.add.reduceat(y, st), 1)
    loss = {k: -np.add.reduceat(y * np.log(p), st) / win for k, p in P.items()}
    top = {k: np.array([a + int(np.argmax(p[a:a + m])) for a, m in zip(st, n)]) for k, p in P.items()}
    fav = np.array([a + int(np.argmin(np.where(pop[a:a + m] > 0, pop[a:a + m], 99))) for a, m in zip(st, n)])      # 1番人気が取り消した時は、残った中で一番人気のある馬
    val = {k: np.column_stack((tan[i], fuku[i], 100.0 * (rk[i] <= 3))) for k, i in {**top, "1番人気": fav}.items()}
    C = pairs(list(P))
    lev = 100 * (1 - .05 / len(C))
    out = {"レース": len(st), "開催日": len(np.unique(d)), "誤差の範囲の幅（主な比べ）": round(lev, 2), "主な比べ: 勝ち馬の読みの差（小さいほど良い）": {}, "参考: ◎［単・複・3着内］": {}, "参考: ◎の差": {}, "参考: 月ごとの◎［レース・単・複・3着内］": {}}
    for a, b in C:
        v = R.interval(d, 1000 * (loss[a] - loss[b])[:, None], lev)[0]
        out["主な比べ: 勝ち馬の読みの差（小さいほど良い）"][f"{a} − {b}"] = {"差": [round(x / 1000, 4) for x in v], "判定": "良い" if v[2] < 0 else "悪い" if v[1] > 0 else "差は言えない"}
        out["参考: ◎の差"][f"{a} − {b}"] = {"単・複・3着内": R.interval(d, val[a] - val[b]), "◎が同じ": round(float((top[a] == top[b]).mean()), 3)}
    out["勝ち馬の読み"] = {k: round(float(v.mean()), 4) for k, v in loss.items()}
    for k, v in val.items():
        out["参考: ◎［単・複・3着内］"][k] = R.interval(d, v)
        out["参考: 月ごとの◎［レース・単・複・3着内］"][k] = {int(m): [int((d // 100 == m).sum()), *[round(float(x), 1) for x in v[d // 100 == m].mean(0)]] for m in np.unique(d // 100)}
    return out


def open_once(lo, hi, raws=None):
    """結果はここで初めて読む"""
    if lo < FIRST:
        sys.exit("もう開けた期間が入っている")
    done = json.load(open(OPENED, encoding="utf-8")) if os.path.exists(OPENED) else []
    if any(lo <= x["最後の日"] and x["初日"] <= hi for x in done):
        sys.exit("この期間は、もう開けた。同じ期間でもう一度は試さない")
    C, X31, order, _ = load(lo, hi)
    P = L.predict(C, X31, order)
    res = R.results([os.path.join(home(lo, hi), "raw.txt"), *raws])
    names = list(next(iter(P.values()))["勝率"])
    with open(OPENED, "w", encoding="utf-8") as f:
        json.dump(done + [{"初日": lo, "最後の日": hi, "AI": {k: [s[:16] for _, s in t] for k, (_, t) in L.models()[0].items()}}], f, ensure_ascii=False, indent=1)
    rows, nopay = [], []
    for r in dict.fromkeys(r for r, _ in order):
        if str(r) not in res or not any(v[0] == 1 for v in res[str(r)].values()):
            nopay.append(r)
    for r, u in order:
        if r not in nopay:
            f, out, t, k, pop = res[str(r)][u]
            assert not out
            rows.append((r, r // 10000, f, t, k, pop or 0, *[P[str(r)]["勝率"][k][str(u)] for k in names]))
    A = np.array(rows, float)
    st = np.flatnonzero(np.r_[True, A[1:, 0] != A[:-1, 0]])
    out = {"期間": [lo, hi], "払戻の記録が無くて外したレース": nopay, **stats(A[:, 1].astype(int), A[:, 2], A[:, 3], A[:, 4], A[:, 5], {k: np.maximum(A[:, 6 + i], 1e-6) for i, k in enumerate(names)}, st)}
    np.savez(os.path.join(home(lo, hi), "rows.npz"), rows=A, names=names)
    with open(os.path.join(STORE, f"benter_five_{lo}_{hi}.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("build", "check", "open"))
    ap.add_argument("lo")
    ap.add_argument("hi")
    for k in ("--hist", "--new", "--um", "--pay"):
        ap.add_argument(k, nargs="*", default=[])
    a = ap.parse_args()
    os.environ["BENTER_END"] = max("2022", a.hi[:4])              # 元データを何年まで読むか（benter_span.py）
    if a.cmd == "build":
        build(a.lo, a.hi, a.hist, a.new, a.um)
    elif a.cmd == "check":
        check(a.lo, a.hi)
    else:
        open_once(a.lo, a.hi, a.pay)
