# -*- coding: utf-8 -*-
"""Benter型移行 段階2の材料: 前走の格と着差（G1）、芝ダ・性別・斤量（G2）、時計（G3）、調教（G4）。
元データから、レースの前日までの情報だけで作る。並びは benter_x.npz の行と同じ。
使い方: python backtest/benter_feats.py cand.jsonl chokyo.jsonl 元データ.txt [元データ.txt ...]
"""
import collections
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jra_zst                                                       # noqa: E402
from build_jra_dataset import S_KETTO, S_KEY, S_UMA, finish, num     # noqa: E402
from benter_span import END, WORK                                    # noqa: E402

G1 = ["lv", "lv1", "dlv", "lvx", "mg1", "mgb", "mga", "la1", "lab"]
G2 = ["sf", "sch", "sr", "sn", "sx", "kin", "kchg"]
G3 = ["sf1", "sfb", "sfa", "af1", "afb", "afa", "btf"]
G4 = ["hz", "hlast", "hl", "wz", "wlast", "wl", "cz", "cnt", "gap"]
GRADE = {b"A": 8, b"B": 7, b"C": 6, b"D": 6, b"L": 5.5, b"F": 8, b"G": 7, b"H": 6}
COND = {b"701": 0, b"702": 1, b"703": 1, b"999": 5}
NAN = float("nan")


def level(ra):
    """レースの格。中央の場（01〜10）だけ"""
    if not b"01" <= ra[19:21] <= b"10":
        return NAN
    if ra[614:615] in GRADE:
        return GRADE[ra[614:615]]
    c = ra[634:637]
    if c in COND:
        return COND[c]
    if c.isdigit():                                      # 005=1勝クラス 010=2勝 016=3勝（昔の賞金の区分も同じ並び）
        v = int(c)
        return 2 if v <= 5 else 3 if v <= 10 else 4 if v <= 20 else NAN
    return NAN


def surf(ra):
    return {b"1": 0, b"2": 1, b"5": 2}.get(ra[705:706], NAN)


def sec(b):
    b = b.decode("ascii", "replace")
    return int(b[0]) * 60 + int(b[1:]) / 10 if b.isdigit() and int(b) > 0 else NAN


def main():
    D = np.load(os.path.join(WORK, "benter_x.npz"))
    pos = {}
    for i, (r, u) in enumerate(zip(np.repeat(D["rid"], D["n"]).tolist(), D["num"].tolist())):
        pos[(r, u)] = i
    F = {k: np.full(len(pos), np.nan, np.float32) for k in G1 + G2 + G3 + G4}
    RA, SE = {}, collections.defaultdict(dict)
    for p in sys.argv[3:]:
        with jra_zst.open_bin(p) as f:
            for x in f:
                if not b"2000" <= x[11:15] <= END.encode() or x[:2] not in (b"RA", b"SE"):
                    continue
                k = bytes(x[S_KEY])
                if x[:2] == b"RA":
                    RA[k] = (level(x), surf(x))
                else:
                    SE[k][num(x[S_UMA])] = (bytes(x[S_KETTO]), finish(x), sec(x[338:342]), num(x[78:79]))
    hist = collections.defaultdict(lambda: collections.deque(maxlen=3))      # 馬 → 直近3走 (格, 着差, 芝ダ)
    cnt = collections.defaultdict(lambda: [0, 0])                             # (馬, 芝ダ) → [走数, 3着内]
    day, todo = None, []
    for k in sorted(SE):
        if k[:8] != day:                                                      # 日が変わったら、前の日の結果を足す
            for h, rec, top3 in todo:
                hist[h].append(rec)
                c = cnt[(h, rec[2])]
                c[0] += 1
                c[1] += top3
            day, todo = k[:8], []
        lv, sf = RA.get(k, (NAN, NAN))
        rid = k[:10] + k[14:16]
        rid = int(rid) if rid.isdigit() else None            # 海外の出走は履歴にだけ使う
        ts = [v[2] for v in SE[k].values() if v[1] == 1]
        win = min((t for t in ts if t == t), default=NAN)
        for u, (h, fin, t, sx) in SE[k].items():
            i = pos.get((rid, u))
            if i is not None:
                H = list(hist[h])[::-1]
                ls = [a for a, _, _ in H if a == a]
                ms = [b for _, b, _ in H if b == b]
                la = [a - b for a, b, _ in H if a == a and b == b]
                F["lv"][i], F["sf"][i], F["sx"][i] = lv, sf, sx or NAN
                if H:
                    F["lv1"][i], F["mg1"][i], F["dlv"][i], F["la1"][i] = H[0][0], H[0][1], lv - H[0][0], H[0][0] - H[0][1]
                    F["sch"][i] = (H[0][2] != sf) if H[0][2] == H[0][2] else NAN
                if ls:
                    F["lvx"][i] = max(ls)
                if ms:
                    F["mgb"][i], F["mga"][i] = min(ms), sum(ms) / len(ms)
                if la:
                    F["lab"][i] = max(la)
                c = cnt.get((h, sf), [0, 0])
                F["sn"][i] = c[0]
                if c[0] >= 3:
                    F["sr"][i] = c[1] / c[0]
            if fin and fin < 99:
                todo.append((h, (lv, min(max(t - win, 0), 5) if t == t and win == win else NAN, sf), fin <= 3))
    for path, names in ((sys.argv[1], ["kin", "kchg"] + G3), (sys.argv[2], G4)):
        with jra_zst.open_bin(path) as f:
            for line in f:
                rid, hs = json.loads(line)
                if not str(rid).isdigit():
                    continue
                for u, v in hs.items():
                    i = pos.get((int(rid), int(u)))
                    if i is not None:
                        for a in names:
                            if v.get(a) is not None:
                                F[a][i] = v[a]
    np.savez(os.path.join(WORK, "benter_feats.npz"), **F)
    m = np.repeat(D["day"], D["n"]) >= 20160101
    print("欠けの割合（2016年〜）", {k: round(float(np.isnan(v[m]).mean()), 2) for k, v in F.items()})


if __name__ == "__main__":
    main()
