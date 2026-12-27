# -*- coding: utf-8 -*-
"""Benter型移行 段階2の材料・その2（血統・騎手・厩舎・レート・展開と枠・適性・条件をそろえた過去走・過去走の中身・
調教の中身・条件と馬主と生産者・相手との比較・当日・マイニング）。
決まりは PREREG_benter_s2c_20261227.md。どれも、そのレースの前の開催日までの情報だけで作る（結果は、日が変わってから足す）。
並びは benter_x.npz の行と同じ。オッズと人気は使わない。
使い方: python backtest/benter_feats2.py 元データ.txt 馬マスタ.txt s.jsonl.cand.tbl s.jsonl.chokyo.tbl
"""
import bisect
import collections
import datetime
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jra_pack                                                                 # noqa: E402
import jra_zst                                                                  # noqa: E402
from benter_feats import surf                                                   # noqa: E402
from benter_span import END, WORK                                              # noqa: E402
from build_jra_cand import MIN_BASE, S_3F, S_TIME, med, t_run                   # noqa: E402
from build_jra_dataset import (R_DIRT_BABA, R_DIST, R_SIBA_BABA, R_TRACK, S_ABN, S_KETTO,   # noqa: E402
                               S_KEY, S_UMA, S_WD, S_WK, S_WT, num)

COLS = {
    "H": ["h_s", "h_ss", "h_sd", "h_sn", "h_b", "h_bs", "h_bd", "h_m", "h_mn", "h_age", "h_mon"],
    "J": ["j_t", "j_w", "j_c", "j_d", "j_up", "j_n", "j_hn", "j_h", "j_tr", "j_mi"],
    "T": ["t_t", "t_w", "t_c", "t_d", "t_r", "t_rc", "t_chg", "t_ts", "t_aw"],
    "R": ["r_e", "r_s", "r_d", "r_k", "r_g", "r_o1", "r_o3", "r_p1", "r_p3"],
    "K": ["k_f", "k_f1", "k_ld", "k_n", "k_r", "k_m", "k_w", "k_u", "k_b"],
    "A": ["a_c", "a_cn", "a_d", "a_dn", "a_t", "a_tu", "a_l", "a_m"],
    "C": [f"c_{x}_{c}{n}" for x in ("k", "m", "s", "u") for c, n in (("a", "z"), ("d", "3"), ("d", "z"), ("j", "3"), ("j", "z"), ("s", "3"), ("s", "z"))],
    "P": ["p_s", "p_a", "p_sd", "p_y", "p_ss", "p_z", "p_zt", "p_k", "p_g", "p_p", "p_p3", "p_b", "p_b1", "p_wt", "p_wd"],
    "X": ["x_c", "x_n", "x_hz", "x_hl", "x_cnt", "x_gap", "x_sz", "x_sn", "x_sr"],
    "O": ["o_w", "o_wn", "o_b", "o_bs", "o_hc", "o_fe", "o_cs", "o_kk"],
    "V": ["v_r", "v_t"],
    "W": ["w_wt", "w_wd", "w_go", "w_te"],
}
M_SRC = ["sfa", "sfb", "afa", "btf", "la1", "lab", "o2r", "jkr", "trr", "kin", "fpf"]
COLS["M"] = [f"m_{a}_{b}" for a in M_SRC for b in ("z", "g")]
NAN = float("nan")
WEST, EAST = {b"07", b"08", b"09", b"10"}, {b"03", b"04", b"05", b"06"}


class Rate:
    """古いものほど軽くした回数。値は [重みつき回数, 当たり1, 当たり2, 最後に足した日]"""
    def __init__(self, half):
        self.half, self.t = half, {}

    def get(self, k, day):
        e = self.t.get(k)
        if e is None:
            return 0.0, 0.0, 0.0
        w = 0.5 ** ((day - e[3]) / self.half)
        return e[0] * w, e[1] * w, e[2] * w

    def add(self, k, day, a, b=0.0):
        n, x, y = self.get(k, day)
        self.t[k] = [n + 1, x + a, y + b, day]

    def rate(self, k, day, prior, m, j=1):
        """少ない時は prior に寄せる（prior を m 回ぶん足す）"""
        e = self.get(k, day)
        return (e[j] + m * prior) / (e[0] + m)


def band(d):
    return 0 if d <= 1400 else 1 if d <= 1800 else 2 if d <= 2200 else 3


def turn(tr):
    return {"11": 0, "12": 0, "13": 0, "14": 0, "15": 0, "16": 0, "23": 0, "25": 0, "10": 2, "29": 2}.get(tr, 1)


def rest_class(d):
    return 0 if d is None else 1 if d <= 13 else 2 if d <= 34 else 3 if d <= 69 else 4 if d <= 180 else 5


def ewm(v):
    """新しいほど重い平均（3走で半分）。v は新しい順、None は抜く"""
    s = w = 0.0
    for i, x in enumerate(v):
        if x is not None:
            c = 0.5 ** (i / 3)
            s, w = s + c * x, w + c
    return s / w if w else NAN


def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else NAN


class Past:
    """条件をそろえた過去走: 条件ごとに、直近3走と全走の平均"""
    def __init__(self):
        self.t = collections.defaultdict(lambda: [collections.deque(maxlen=3), 0, 0.0])

    def add(self, k, v):
        if v is not None:
            e = self.t[k]
            e[0].append(v)
            e[1], e[2] = e[1] + 1, e[2] + v

    def get(self, k):
        e = self.t.get(k)
        return (sum(e[0]) / len(e[0]), e[2] / e[1]) if e else (NAN, NAN)


def read(raw, um):
    RA, SE, PED = {}, collections.defaultdict(list), {}
    with jra_zst.open_bin(raw) as f:
        for x in f:
            if x[11:15] > END.encode():                              # ふつうは2023年以降を読まない
                continue
            k = bytes(x[S_KEY])
            if x[:2] == b"RA":
                tr = x[R_TRACK].decode("ascii", "replace")
                g = num(x[R_SIBA_BABA] if tr[:1] == "1" else x[R_DIRT_BABA])
                f3, l3 = num(x[969:972]), num(x[975:978])
                RA[k] = (surf(x), num(x[R_DIST]), tr, g, (f3 - l3) / 10 if f3 and l3 else None, num(x[887:888]),
                         num(x[621:622]), x[619:620] == b"2", b" ABCDE".find(x[709:710]))
            elif x[:2] == b"SE":
                fin = num(x[334:336])
                fin = fin if fin else 99 if x[S_ABN] in (b"4", b"5") else None
                if fin:
                    c = [num(x[a:a + 2]) for a in (351, 353, 355, 357)]
                    a3 = (num(x[S_3F]) or 0) / 10
                    SE[k].append((num(x[S_UMA]), bytes(x[S_KETTO]), fin, bytes(x[296:301]), bytes(x[85:90]), num(x[84:85]), num(x[322:323]),
                                  num(x[S_WK]), next((v for v in c if v), None), t_run(x[S_TIME]), a3 if 25 < a3 < 60 else None,
                                  (num(x[365:373]) or 0) / 100, 1 if x[294:295] == b"1" else 0, num(x[S_WT]), num(x[S_WD]), next((v for v in c[::-1] if v), None),
                                  bytes(x[98:104]), num(x[288:291])))
    with jra_zst.open_bin(um) as f:
        for x in f:
            if x[:2] == b"UM":                                       # 父・母・母父と生年月日だけ（通算成績の欄は未来が混ざるので読まない）
                PED[bytes(x[11:21])] = tuple(bytes(x[a:a + 46]).strip(b" \x81\x40") for a in (204, 250, 388)) + (x[38:46].decode("ascii", "replace"), bytes(x[882:890]))
    return RA, SE, PED


def side(path):
    """jra_pack.py の表 → {(レース, 馬番): 値}。END の年まで"""
    import json
    out = {}
    if path:
        for line in jra_pack.Table(path).lines():
            rid, hs = json.loads(line)
            if str(rid)[:4] <= END and str(rid).isdigit():          # 海外のレースは番号に英字が入る
                for u, v in hs.items():
                    out[int(rid), int(u)] = v
    return out


def czone(c):
    """調教の形: 速さ（なし・遅い・ふつう・速い）×本数（2本まで・4本まで・それ以上）"""
    z = c.get("cz")
    return (0 if z is None else 1 if z < 0 else 2 if z < .8 else 3) * 3 + (0 if c["cnt"] <= 2 else 1 if c["cnt"] <= 4 else 2)


def build(D, raw, um, cand=None, chk=None, late=False):
    """late=True は、朝の予想と同じ条件: 確定した成績は開催の翌日（月曜など）に届くので、日曜の朝には土曜の結果がまだ無い"""
    pos = {(r, u): i for i, (r, u) in enumerate(zip(np.repeat(D["rid"], D["n"]).tolist(), D["num"].tolist()))}
    names = [c for g in "HJTRKACPXOVW" for c in COLS[g]]
    F = {c: np.full(len(pos), np.nan, np.float32) for c in names}
    RA, SE, PED = read(raw, um)
    print("読んだ", len(RA), "レース", len(PED), "頭の血統", flush=True)

    sire, jk, tr_, gate, pace_c = Rate(730), Rate(365), Rate(365), Rate(1095), collections.defaultdict(lambda: [0, 0.0])
    past = Past()
    hold, good = Rate(730), Rate(365)
    train = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0.0]))     # 馬 → 調教の項目 → [回数, 合計]
    cand, chk = side(cand), side(chk)
    elo, cond = {}, collections.defaultdict(lambda: [0, 0.0])
    hist = collections.defaultdict(lambda: collections.deque(maxlen=10))
    prize, lastj, lastt, blk_used = collections.Counter(), {}, {}, set()
    base_f, base_c = collections.defaultdict(list), collections.defaultdict(list)
    by_day = collections.defaultdict(list)
    for k in SE:
        by_day[k[:8]].append(k)
    def settle(day, done):
        """その日の結果を足す（この日のレースの材料には入らない）"""
        for rid, rows, jyo, sf, dist, track, going, lap, bd, flat, e0, es in done:
            n = len(rows)
            rank = [min(r[2], 90) for r in rows]
            sc = [(sum(y > x for y in rank) + .5 * (sum(y == x for y in rank) - 1)) / max(n - 1, 1) for x in rank]
            run = sf in (0, 1) and bool(dist)
            base = lp = None
            if run:
                kf, kc = (jyo, dist, track[:1], going), (jyo, dist, track[:1])
                bl = base_f[kf] if len(base_f[kf]) >= MIN_BASE else base_c[kc]
                base = med(bl) if len(bl) >= MIN_BASE else None
                if lap is not None:
                    pc = pace_c[kc]
                    lp = lap - pc[1] / pc[0] if pc[0] >= MIN_BASE else None
            win = min((r[9] for r in rows if r[2] == 1 and r[9]), default=None)
            f3 = [r[10] for r in rows if r[10]]
            f3m = sum(f3) / len(f3) if f3 else None
            for m, (r, s) in enumerate(zip(rows, sc)):
                u, h, fin, j, t, aff, mi, wk, c1, tm, a3, pz, blk, wt, wd, c4, ow, kin = r
                q = {"day": day, "dist": dist, "sf": sf, "fin": fin, "c1": c1, "fc": c1 / n if c1 else None, "rk": 1 - s, "pf": None, "op": None,
                     "s": (base - tm) / (dist / 200) if base and tm else None, "a": f3m - a3 if f3m and a3 else None, "pz": pz, "wt": wt, "lap": lp,
                     "gain": c1 / n - (1 - s) if c1 else None}
                if flat:
                    for tag, E in ((9, e0), (sf, es)):
                        me = E[m]
                        ex = sum(1 / (1 + 10 ** ((x[0] - me[0]) / 400)) for i, x in enumerate(E) if i != m) / (n - 1)
                        elo[(h, tag)] = (me[0] + (100 / (1 + me[1] / 5) + 20) * (s - ex), me[1] + 1)
                        if tag == 9:
                            q["pf"], q["op"] = s - ex, (sum(x[0] for x in E) - me[0]) / (n - 1)
                    for key in ((h, jyo, sf), (h, sf, bd), (h, "t", turn(track))):
                        c = cond[key]
                        c[0], c[1] = c[0] + 1, c[1] + q["pf"]
                    a, b = fin <= 3, fin == 1
                    sire.add("all", day, a, b)
                    p = PED.get(h)
                    if p:
                        for key in (("s", p[0]), ("s", p[0], sf), ("s", p[0], sf, bd), ("b", p[2]), ("b", p[2], sf), ("b", p[2], sf, bd), ("m", p[1]), ("own", h)):
                            sire.add(key, day, a, b)
                    for key in (j, (j, jyo, sf), (j, sf, bd), (j, h), (j, t, "t")):
                        jk.add(key, day, a, b)
                    rc = rest_class(day - hist[h][-1]["day"] if hist[h] else None)
                    for key in (t, (t, jyo, sf), (t, sf, bd), (t, "r", rc)):
                        tr_.add(key, day, a, b)
                    hold.add(("w", ow), day, a, b)
                    if p:
                        hold.add(("b", p[4]), day, a, b)
                        hold.add(("b", p[4], sf), day, a, b)
                    c = chk.get((rid, u))
                    if c:
                        good.add((t, "形", czone(c)), day, a)
                        for x in ("hz", "hl", "cnt", "gap"):
                            if c.get(x) is not None:
                                e = train[h][x]
                                e[0], e[1] = e[0] + 1, e[1] + c[x]
                        if a:
                            for x in ("cz", "cnt"):
                                if c.get(x) is not None:
                                    good.add((t, x), day, c[x])
                    gate.add((jyo, sf, bd, wk), day, s)
                    if c1 and c1 / n <= .3:
                        gate.add(("前", jyo, dist, track), day, s)
                if run and fin == 1 and tm:
                    bisect.insort(base_f[kf], tm)
                    bisect.insort(base_c[kc], tm)
                hist[h].append(q)
                if run:
                    mg = min(max(tm - win, 0), 5) if tm and win else None
                    for x, v in (("k", 1 - s), ("m", mg), ("s", q["s"]), ("u", c4 / n - (1 - s) if c4 else None)):
                        past.add((h, x), v)
                        for c, key in (("d", dist), ("j", jyo), ("s", sf)):
                            past.add((h, x, c, key), v)
                prize[h] += pz
                lastj[h], lastt[h] = j, t
                if blk:
                    blk_used.add(h)
            if run and lap is not None:
                pc[0], pc[1] = pc[0] + 1, pc[1] + lap

    wait = []                                                        # 走り終えて、まだ足していない日
    for d8 in sorted(by_day):
        day = datetime.date(int(d8[:4]), int(d8[4:6]), int(d8[6:8])).toordinal()
        if wait and day - wait[-1][0] >= 3:                          # late: 土日・連休の結果は、続きの開催が終わってから足す
            for x in wait:
                settle(*x)
            wait = []
        done = []
        for k in sorted(by_day[d8]):
            sf, dist, track, going, lap, sky, hc, fe, cs = RA.get(k, (NAN, None, "", None, None, None, None, None, None))
            rows, jyo = SE[k], k[8:10]
            n = len(rows)
            flat = sf in (0, 1) and b"01" <= jyo <= b"10" and bool(dist) and n >= 5
            bd = band(dist) if dist else None
            rid = k[:10] + k[14:16]
            rid = int(rid) if rid.isdigit() else None
            at = [pos.get((rid, r[0])) for r in rows]
            if flat:
                e0 = [elo.get((r[1], 9), (1500.0, 0)) for r in rows]
                es = [elo.get((r[1], sf), (e[0], 0)) for r, e in zip(rows, e0)]
            if flat and any(i is not None for i in at):
                g3, gw = sire.rate("all", day, .21, 1), sire.rate("all", day, .07, 1, 2)
                fc = []
                for r in rows:
                    v = [q["fc"] for q in list(hist[r[1]])[-5:] if q["fc"] is not None]
                    fc.append(sum(v) / len(v) if v else None)
                known = [x for x in fc if x is not None]
                for (u, h, fin, j, t, aff, mi, wk, c1, tm, a3, pz, blk, wt, wd, c4, ow, kin), i, f1, eo, e2 in zip(rows, at, fc, e0, es):
                    if i is None:
                        continue
                    H = list(hist[h])[::-1]
                    o = {}
                    # 血統
                    p = PED.get(h)
                    if p:
                        for nm, x in (("s", p[0]), ("b", p[2])):
                            a = sire.rate((nm, x), day, g3, 30)
                            b = sire.rate((nm, x, sf), day, a, 30)
                            o["h_" + nm], o[f"h_{nm}s"], o[f"h_{nm}d"] = a, b, sire.rate((nm, x, sf, bd), day, b, 30)
                        o["h_sn"] = math.log1p(sire.get(("s", p[0]), day)[0])
                        own = sire.get(("own", h), day)
                        dam = sire.get(("m", p[1]), day)                # 兄弟（自分の分は引く）
                        dn = max(dam[0] - own[0], 0)
                        o["h_m"], o["h_mn"] = (max(dam[1] - own[1], 0) + 5 * o["h_s"]) / (dn + 5), dn
                        if p[3].isdigit() and p[3][4:] > "0000":
                            try:
                                o["h_age"], o["h_mon"] = day - datetime.date(int(p[3][:4]), int(p[3][4:6]), int(p[3][6:])).toordinal(), int(p[3][4:6])
                            except ValueError:
                                pass
                    # 騎手
                    a = o["j_t"] = jk.rate(j, day, g3, 50)
                    o["j_w"] = jk.rate(j, day, gw, 50, 2)
                    o["j_c"], o["j_d"] = jk.rate((j, jyo, sf), day, a, 50), jk.rate((j, sf, bd), day, a, 50)
                    if h in lastj:
                        o["j_up"] = a - jk.rate(lastj[h], day, g3, 50)
                    o["j_n"] = math.log1p(jk.get(j, day)[0])
                    o["j_hn"], o["j_h"] = jk.get((j, h), day)[0], jk.rate((j, h), day, a, 3)
                    o["j_tr"], o["j_mi"] = jk.rate((j, t, "t"), day, a, 20), mi
                    # 厩舎
                    rc = rest_class(day - H[0]["day"] if H else None)
                    a = o["t_t"] = tr_.rate(t, day, g3, 50)
                    o["t_w"] = tr_.rate(t, day, gw, 50, 2)
                    o["t_c"], o["t_d"], o["t_r"] = tr_.rate((t, jyo, sf), day, a, 50), tr_.rate((t, sf, bd), day, a, 50), tr_.rate((t, "r", rc), day, a, 30)
                    o["t_rc"], o["t_ts"] = rc, aff
                    if h in lastt:
                        o["t_chg"] = lastt[h] != t
                    o["t_aw"] = (aff == 1 and jyo in WEST) or (aff == 2 and jyo in EAST)
                    # レート
                    o["r_e"], o["r_s"] = eo[0], e2[0]
                    oth = [x[0] for x in e0]
                    o["r_d"] = eo[0] - (sum(oth) - eo[0]) / (n - 1)
                    o["r_k"] = sum(x > eo[0] for x in oth) / n
                    rest = sorted(oth, reverse=True)
                    o["r_g"] = eo[0] - (rest[1] if rest[0] == eo[0] else rest[0])
                    fl = [q for q in H if q["pf"] is not None]
                    if fl:
                        o["r_o1"], o["r_o3"] = fl[0]["op"], mean([q["op"] for q in fl[:3]])
                        o["r_p1"], o["r_p3"] = fl[0]["pf"], mean([q["pf"] for q in fl[:3]])
                    # 展開と枠
                    if f1 is not None:
                        o["k_f"], o["k_f1"] = f1, next(q["fc"] for q in H if q["fc"] is not None)
                        o["k_ld"] = mean([None if q["fc"] is None else float(q["c1"] == 1) for q in H[:5]])
                        o["k_r"] = sum(x < f1 for x in known) / len(known)
                    o["k_n"] = sum(x <= .25 for x in known) - (f1 is not None and f1 <= .25)
                    ot = sum(known) - (f1 or 0)
                    m = len(known) - (f1 is not None)
                    if m:
                        o["k_m"] = ot / m
                    o["k_w"], o["k_u"] = gate.rate((jyo, sf, bd, wk), day, .5, 200), u / n
                    o["k_b"] = gate.rate(("前", jyo, dist, track), day, .5, 100)
                    # 適性（レートの見込みより走れたか。少ない時は0に寄せる）
                    for nm, key in (("c", (h, jyo, sf)), ("d", (h, sf, bd)), ("t", (h, "t", turn(track)))):
                        c = cond.get(key, (0, 0.0))
                        o["a_" + nm] = c[1] / (c[0] + 2)
                        if nm != "t":
                            o[f"a_{nm}n"] = c[0]
                    o["a_tu"] = turn(track)
                    v = [q["dist"] for q in H if q["dist"] and q["fin"] <= 3]
                    if v:
                        o["a_l"] = dist - sum(v) / len(v)
                    v = [q["pf"] for q in fl if q["sf"] == sf and abs(q["dist"] - dist) <= 200]
                    if v:
                        o["a_m"] = max(v)
                    # 条件をそろえた過去走（k 着順の割合・m 着差・s 時計指数・u 最後の直線で上げた順位）
                    for x in "kmsu":
                        o[f"c_{x}_az"] = past.get((h, x))[1]
                        for c, key in (("d", dist), ("j", jyo), ("s", sf)):
                            o[f"c_{x}_{c}3"], o[f"c_{x}_{c}z"] = past.get((h, x, c, key))
                    # 調教の中身（その馬のふだん・厩舎が好走した時との差）
                    c = chk.get((rid, u))
                    if c:
                        o["x_c"], o["x_n"] = c.get("cz"), c["cnt"]
                        for a in ("hz", "hl", "cnt", "gap"):
                            e = train[h].get(a, (0, 0.0))
                            if e[0] >= 2 and c.get(a) is not None:
                                o["x_" + a] = c[a] - e[1] / e[0]
                        for nm, a in (("sz", "cz"), ("sn", "cnt")):
                            e = good.get((t, a), day)
                            if e[0] >= 10 and c.get(a) is not None:
                                o["x_" + nm] = c[a] - e[1] / e[0]
                        o["x_sr"] = good.rate((t, "形", czone(c)), day, o["t_t"], 30)
                    # 条件・馬主・生産者
                    a = o["o_w"] = hold.rate(("w", ow), day, g3, 30)
                    o["o_wn"] = math.log1p(hold.get(("w", ow), day)[0])
                    if p:
                        a = o["o_b"] = hold.rate(("b", p[4]), day, g3, 30)
                        o["o_bs"] = hold.rate(("b", p[4], sf), day, a, 30)
                    o["o_hc"], o["o_fe"], o["o_cs"] = hc, fe, cs
                    if kin:
                        o["o_kk"] = sum(1 for x in rows if x[17] and x[17] > kin) / n
                    # マイニング予想（オッズは使われていない。発走の約1時間前に出る）
                    c = cand.get((rid, u)) or {}
                    o["v_r"], o["v_t"] = c.get("dmr"), c.get("dmt")
                    # 当日にしか分からないもの
                    o["w_wt"], o["w_wd"], o["w_go"], o["w_te"] = wt, wd, going, sky
                    # 過去走の中身
                    S = [q["s"] for q in H]
                    o["p_s"], o["p_a"] = ewm(S), ewm([q["a"] for q in H])
                    v = [x for x in S if x is not None]
                    if len(v) >= 3:
                        o["p_sd"] = float(np.std(v))
                    v = [q["s"] for q in H if q["s"] is not None and day - q["day"] <= 365]
                    if v:
                        o["p_y"] = max(v)
                    o["p_ss"] = ewm([q["s"] if q["sf"] == sf else None for q in H])
                    if H:
                        o["p_z"], o["p_zt"] = math.log1p(sum(q["pz"] for q in H[:5]) / len(H[:5])), math.log1p(prize[h])
                        o["p_k"] = ewm([q["rk"] for q in H])
                        o["p_g"], o["p_p"], o["p_p3"] = H[0]["gain"], H[0]["lap"], mean([q["lap"] for q in H[:3]])
                        w = [q["wt"] for q in H if q["wt"]]
                        if w:
                            o["p_wt"] = w[0]
                        if len(w) > 1:
                            o["p_wd"] = w[0] - w[1]
                    o["p_b"], o["p_b1"] = blk, blk and h not in blk_used
                    for c, x in o.items():
                        if x is not None:
                            F[c][i] = x
            done.append((rid, rows, jyo, sf, dist, track, going, lap, bd, flat, e0 if flat else None, es if flat else None))
        wait.append((day, done))
        if not late:
            settle(*wait.pop())
    return F


def rivals(D, F):
    """相手との比較: 決めておいた列ごとに、出走馬の中での偏差（z）と、自分以外の一番良い馬との差（g）"""
    from benter_s0 import F31
    Z = np.load(os.path.join(WORK, "benter_feats.npz"))
    st = np.concatenate([[0], np.cumsum(D["n"])[:-1]])
    r = np.repeat(np.arange(len(D["n"])), D["n"])
    X = D["X"]
    for a in M_SRC:
        x = (X[:, F31.index(a)] if a in F31 else Z[a]).astype(float)
        ok = np.isfinite(x)
        y = np.where(ok, x, 0)
        c = np.add.reduceat(ok.astype(float), st)
        mu = np.add.reduceat(y, st) / np.maximum(c, 1)
        sd = np.sqrt(np.maximum(np.add.reduceat(np.where(ok, (y - mu[r]) ** 2, 0), st) / np.maximum(c, 1), 0))
        with np.errstate(divide="ignore", invalid="ignore"):
            F[f"m_{a}_z"] = np.where(ok & (sd[r] > 1e-9), (x - mu[r]) / sd[r], np.nan).astype(np.float32)
        s = -1 if a in ("fpf",) else 1                               # fpf は小さいほど前
        v = np.where(ok, s * x, -np.inf)
        o = np.lexsort((-v, r))
        top, sec = v[o][st], v[o][st + 1]
        first = np.zeros(len(x), bool)
        first[o[st]] = True
        g = s * x - np.where(first, sec[r], top[r])
        F[f"m_{a}_g"] = np.where(ok & np.isfinite(g), g, np.nan).astype(np.float32)


def main():
    D = np.load(os.path.join(WORK, "benter_x.npz"))
    F = build(D, *sys.argv[1:5])
    rivals(D, F)
    np.savez(os.path.join(WORK, "benter_feats2.npz"), **F)
    m = np.repeat(D["day"], D["n"]) >= 20160101
    for g, cs in COLS.items():
        print(g, {c: [round(float(np.isnan(F[c][m]).mean()), 2), round(float(np.nanmean(F[c][m])), 3)] for c in cs})


if __name__ == "__main__":
    main()
