# -*- coding: utf-8 -*-
"""これから走るレースの予想を、固めた木で作る（買わずに記録するため）。朝のAI（オッズなしの f）と、いまのAI（ltr_model_jra.txt）を並べる。
材料は、確定した成績（データ区分7）と、その日の出走表（データ区分2〜6）だけ。作り方は検証の表と同じプログラムをそのまま使う:
その日の出走表に、にせの結果（着順＝馬番、時計・通過順・賞金は空）を入れて1日ぶん足す。どの材料も、その日の結果はその日の材料に入れない決まりなので、
にせの結果は予想に入らない（benter_live_test.py が、にせの着順を変えても1つも変わらないことを確かめる）。
使い方: python backtest/benter_live.py 日付 出力.json --hist 成績の元データ… --new あとから取ったぶん… --um 馬マスタ… [--work 作業フォルダ] [--replay]
  --replay: 走り終えた日を、朝の状態に戻して作り直す（確かめ用。その日の結果は消してから使う）
"""
import argparse
import collections
import concurrent.futures as cf
import datetime
import hashlib
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
FROZEN = os.path.join(HERE, "store", "discovery", "benter_final_frozen_2022.json")
NEXT = os.path.join(HERE, "store", "discovery", "benter_s2d.json")                # 次の候補（騎手を足したAI・学習の年を変えたAI）
OLD = os.path.join(HERE, "ltr_model_jra.txt")
KEY, KIND, KETTO = slice(11, 27), slice(2, 3), slice(30, 40)


def models():
    """名前 → (列, [(木のファイル, sha256)])。木は公開リポには入れない（BENTER_TREES か nardata/final に置く）"""
    Z = json.load(open(FROZEN, encoding="utf-8"))
    M = {"朝のAI": (Z["列"], [(f"f_2022_{t['種']}.txt", t["sha256"]) for t in Z["木"]])}
    if os.path.exists(NEXT):
        for k, v in json.load(open(NEXT, encoding="utf-8")).get("固めた", {}).items():
            M[{"J": "騎手を足したAI", "A": "最近だけのAI", "B": "全部の年のAI"}[k]] = (v["列"], [(f"f_{k}_{t['種']}.txt", t["sha256"]) for t in v["木"]])
    return M, Z["現行のモデル"]["sha256"], Z["現行の温度"]


class Stop(Exception):
    """予想を作れない（理由つき）。だまって欠けた予想を出さない"""


def central(x):
    return b"01" <= x[19:21] <= b"10"


def blank(x, fake):
    """出走表の1行に、にせの結果を入れて、確定した行の形にする。元の行に結果があっても全部消す"""
    y = bytearray(x)
    y[2:3] = b"7"
    if x[:2] == b"RA":
        y[888:890] = b"00"                             # 芝・ダートの馬場状態（888・889）
        y[887:888] = b"0"                                        # 天気
        y[969:981] = b"0" * 12                                   # 前後半の3・4ハロン
        return bytes(y)
    y[324:331] = b"000 000"                                 # 馬体重・増減
    y[331:332] = b"0"
    y[334:336] = b"%02d" % fake
    y[338:342] = b"0000"                                         # 走破時計
    y[351:359] = b"00000000"                                     # 通過順
    y[359:365] = b"000000"                                       # オッズ・人気
    y[365:381] = b"0" * 16                                       # 賞金
    y[390:393] = b"000"                                          # 上がり3ハロン
    return bytes(y)


def entries(new, day, replay=False):
    """その日の出走表。レースごとに一番新しい取得ぶん。取消・除外が分かっている馬は抜く"""
    ra, se = {}, collections.defaultdict(dict)
    for x in new:
        if x[11:19] != day or not central(x):
            continue
        ok = x[KIND] in b"23456" or (replay and x[KIND] == b"7")
        if x[:2] == b"RA":
            if x[KIND] == b"9":                                  # 開催中止
                ra.pop(bytes(x[KEY]), None)
            elif ok:
                ra[bytes(x[KEY])] = x
        elif x[:2] == b"SE" and ok:
            se[bytes(x[KEY])][bytes(x[KETTO])] = x
    out = {}
    for k, r in sorted(ra.items()):
        hs = [h for h in se[k].values() if h[331:332] not in (b"1", b"2", b"3")]
        nums = [int(h[28:30]) for h in hs if h[28:30].isdigit()]
        if len(hs) != len(nums) or 0 in nums or len(set(nums)) != len(nums):
            raise Stop(f"馬番の決まっていない出走表: {k.decode()}")
        if len(hs) >= 5:
            out[k] = (r, sorted(hs, key=lambda h: int(h[28:30])))
    return out


def lines(paths):
    import jra_zst
    for p in paths:
        with jra_zst.open_bin(p) as f:
            for x in f:
                if x[:2] in (b"RA", b"SE"):
                    yield x


def merge(day, hist, new, out, replay=False, fake=None):
    """元データをまとめて1つにする: 前の日までの確定した成績＋その日の出走表（にせの結果つき）。返すのは (出走表, 最後に成績のある日)"""
    N = list(lines(new))
    H = [] if not replay else [x for x in lines(hist) if x[11:19] == day]
    E = entries(H + N, day, replay)
    if not E:
        raise Stop(f"{day.decode()} の出走表が無い")
    R, S = {}, collections.defaultdict(dict)
    for x in N:                                                  # あとから取ったぶんは、同じレースを丸ごと置き換える
        if x[KIND] == b"7" and x[11:19] < day and central(x):
            if x[:2] == b"RA":
                R[bytes(x[KEY])] = x
            else:
                S[bytes(x[KEY])][bytes(x[KETTO])] = x
    last = max([k[:8] for k in S], default=b"")
    with open(out, "wb") as o:
        for x in lines(hist):
            if x[KIND] == b"7" and x[11:19] < day and central(x) and bytes(x[KEY]) not in S:
                o.write(x)
                last = max(last, x[11:19])
        for k in sorted(S):
            if k in R:
                o.write(R[k])
                o.writelines(S[k].values())
        for k, (r, hs) in E.items():
            o.write(blank(r, 0))
            for i, h in enumerate(hs):
                o.write(blank(h, int(h[28:30]) if fake is None else fake(i, len(hs))))
    return E, last.decode()


def base31(work, day):
    """いまのAIと同じ31列。騎手・調教師の通算は、にせの結果の分を引いてから使う"""
    raw, js = os.path.join(work, "raw.txt"), os.path.join(work, "bt.jsonl")
    env = {k: v for k, v in os.environ.items() if k not in ("JRA_STRICT", "JRA_EXTRA_DUMPS")} | {"JRA_DUMPS": raw, "JRA_OUT": js}
    subprocess.run([sys.executable, os.path.join(HERE, "build_jra_dataset.py")], env=env, check=True, stdout=subprocess.DEVNULL)
    R, want = [], '"d": "%s"' % day
    with open(js, encoding="utf-8") as f:
        for x in f:
            if want in x[:80]:
                R.append(json.loads(x))
    T = []
    for s in (".jockeys", ".trainers"):
        with open(js + s, encoding="utf-8") as f:
            T.append({a: [n, t] for a, n, t in map(json.loads, f)})
    os.remove(js)
    return R, T


def times(work):
    """走破時計の材料（厳密モード）。その日のぶんだけ残す"""
    raw, js = os.path.join(work, "raw.txt"), os.path.join(work, "c.jsonl")
    env = {k: v for k, v in os.environ.items() if k != "JRA_EXTRA_DUMPS"} | {"JRA_DUMPS": raw, "JRA_OUT": js, "JRA_STRICT": "1"}
    subprocess.run([sys.executable, os.path.join(HERE, "build_jra_cand.py")], env=env, check=True, stdout=subprocess.DEVNULL)
    return js + ".cand"


def feats1(work, cand):
    import benter_feats as B
    B.WORK, sys.argv = work, ["x", cand, os.devnull, os.path.join(work, "raw.txt")]
    sys.stdout = open(os.devnull, "w")
    B.main()


def feats2(work, um):
    import numpy as np

    import benter_feats2 as B
    sys.stdout = open(os.devnull, "w")
    import benter_feats4 as Q
    D, raw = np.load(os.path.join(work, "benter_x.npz")), os.path.join(work, "raw.txt")
    np.savez(os.path.join(work, "benter_feats2.npz"), **B.build(D, raw, um), **Q.build(D, raw))


def rows(day, hist, new, um, work, replay=False, fake=None):
    """その日の全部の馬の材料。戻り値は (列の名前 → 値, 31列, [(レース, 馬番)], 成績のある最後の日, 血統の無い馬の数)"""
    import numpy as np

    from benter_s0 import F31
    import bt_train_ltr as T
    E, last = merge(day.encode(), hist, new, os.path.join(work, "raw.txt"), replay, fake)
    k = [(int((a[:10] + a[14:16]).decode()), hs) for a, (_, hs) in E.items()]
    np.savez(os.path.join(work, "benter_x.npz"), rid=np.array([a for a, _ in k]), n=np.array([len(b) for _, b in k]), day=np.full(len(k), int(day)),
             num=np.array([int(h[28:30]) for _, b in k for h in b]))
    ums = os.path.join(work, "um.txt")
    with open(ums, "wb") as o:                                   # 同じ馬は、あとの行が勝つ
        import jra_zst
        for p in um:
            with jra_zst.open_bin(p) as f:
                o.writelines(x for x in f if x[:2] == b"UM")
    with cf.ProcessPoolExecutor(3) as ex:
        a, c, g = ex.submit(base31, work, day), ex.submit(times, work), ex.submit(feats2, work, ums)
        ex.submit(feats1, work, c.result()).result()
        (R, (J, Q)), _ = a.result(), g.result()
    info = {(a, int(h[28:30])): h for a, hs in k for h in hs}
    name = lambda h, s: h[s].decode("cp932", "replace").strip()   # noqa: E731
    JK, TR = slice(306, 314), slice(90, 98)
    top3 = {x: int(h[28:30]) <= 3 for x, h in info.items()} if fake is None else \
        {(a, int(h[28:30])): fake(i, len(hs)) <= 3 for a, hs in k for i, h in enumerate(hs)}
    for x, h in info.items():                                    # にせの結果を引く
        for t, s in ((J, JK), (Q, TR)):
            if name(h, s):
                t[name(h, s)][0] -= 1
                t[name(h, s)][1] -= top3[x]
    X = {}
    for rc in R:
        for h in rc["h"]:
            v = info[int(rc["rid"]), int(h["n"])]
            for c, t, s in (("jkr", J, JK), ("trr", Q, TR)):
                n, w = t.get(name(v, s), (0, 0))
                h[c] = round(w / n, 4) if n >= 50 else None
            X[int(rc["rid"]), int(h["n"])] = [T.fval(h, rc, c) for c in F31]
    order = [(a, int(h[28:30])) for a, hs in k for h in hs]
    if sorted(X) != sorted(order):
        raise Stop("31列の表と出走表で、馬が合わない")
    X31 = np.array([X[a] for a in order], np.float64)
    f1, f2 = (np.load(os.path.join(work, p)) for p in ("benter_feats.npz", "benter_feats2.npz"))
    C = {c: X31[:, i].astype(np.float32) for i, c in enumerate(F31)} | {c: f1[c] for c in f1.files} | {c: f2[c] for c in f2.files}
    with open(ums, "rb") as f:
        have = {bytes(x[11:21]) for x in f}
    return C, X31, order, last, sum(bytes(h[KETTO]) not in have for h in info.values())


def predict(C, X31, order):
    """固めた木3本の平均 → レースの中の勝率。いまのAIは、固めた温度で点数を勝率に直す。戻り値は レース → {◎: {AI: 馬番}, 勝率: {AI: {馬番: 値}}}"""
    import lightgbm as lgb
    import numpy as np
    M, old, temp = models()
    home = os.environ.get("BENTER_TREES") or os.path.join(HERE, "nardata", "final")
    Z = {}
    for k, (names, trees) in M.items():
        X, z = np.column_stack([C[c] for c in names]), np.zeros(len(order))
        for p, sha in trees:
            p = os.path.join(home, p)
            if hashlib.sha256(open(p, "rb").read()).hexdigest() != sha:
                raise Stop(f"固めた木と違う: {p}")
            z += lgb.Booster(model_file=p).predict(X, num_threads=2) / len(trees)
        Z[k] = z
    if hashlib.sha256(open(OLD, "rb").read()).hexdigest() != old:
        raise Stop("いまのAIのモデルが、固めた時と違う")
    Z["いまのAI"] = lgb.Booster(model_file=OLD).predict(X31, num_threads=2) / temp
    at, res = collections.defaultdict(list), {}
    for i, (r, _) in enumerate(order):
        at[r].append(i)
    for r, ix in at.items():
        u, top, prob = [order[i][1] for i in ix], {}, {}
        for k, z in Z.items():
            v = z[ix]
            top[k] = u[max(range(len(u)), key=lambda i: (v[i], -u[i]))]      # 同じ点数なら馬番の小さい方
            e = np.exp(v - v.max())
            prob[k] = {str(a): round(float(b), 5) for a, b in zip(u, e / e.sum())}
        res[str(r)] = {"◎": top, "勝率": prob}
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("day")
    ap.add_argument("out")
    ap.add_argument("--hist", nargs="+", required=True)
    ap.add_argument("--new", nargs="*", default=[])
    ap.add_argument("--um", nargs="+", required=True)
    ap.add_argument("--work")
    ap.add_argument("--replay", action="store_true")
    a = ap.parse_args()
    os.environ["BENTER_END"] = max("2022", a.day[:4])             # 元データを何年まで読むか（benter_span.py）
    with tempfile.TemporaryDirectory(dir=a.work) as w:
        C, X31, order, last, noped = rows(a.day, a.hist, a.new, a.um, w, a.replay)
    import numpy as np
    d = lambda s: datetime.date(int(s[:4]), int(s[4:6]), int(s[6:]))      # noqa: E731
    gap = (d(a.day) - d(last)).days
    if gap > 21:                                                 # 材料が古い（取り込みが止まっている）時は出さない。中央は2週続けて休むことが無い
        raise Stop(f"成績が {last} までしか無い（{gap}日前）")
    sch = {str(int((k[:10] + k[14:16]).decode())): r[873:877].decode() for k, (r, _) in entries(lines((a.hist if a.replay else []) + a.new), a.day.encode(), a.replay).items()}
    R = {"日": a.day, "成績のある最後の日": last, "モデル": {k: [x[:16] for _, x in t] for k, (_, t) in models()[0].items()} | {"いまのAI": [models()[1][:16]]},
         "血統の無い馬": noped, "頭数": len(order), "列の欠け": {c: round(float(np.isnan(v).mean()), 3) for c, v in C.items() if np.isnan(v).any()}, "発走": sch, "レース": predict(C, X31, order)}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, sort_keys=True)
    print(a.day, len(R["レース"]), "レース", len(order), "頭 成績は", last, "まで。朝のAIといまのAIの◎が同じ", sum(v["◎"]["朝のAI"] == v["◎"]["いまのAI"] for v in R["レース"].values()))


if __name__ == "__main__":
    try:
        main()
    except Stop as e:
        sys.exit(f"予想を作らない: {e}")
