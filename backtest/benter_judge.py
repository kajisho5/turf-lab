# -*- coding: utf-8 -*-
"""Benter型移行の判定器。決まりは PREREG_benter_s1_20261227.md。
予測（Pred）2つと結果（Truth）を受け取り、採用／不採用／差なし／無効／人間の判断 のどれかを理由つきで返す。
候補の側が計算した集計値は受け取らない。
"""
from dataclasses import dataclass, field

import numpy as np

SEED, NBOOT = 20261227, 10000
LEAK = {False: 0.02, True: 0.10}                        # 市場より良すぎる時の警告の境界（オッズを使わない／使う）


@dataclass
class Truth:
    """結果。1行=1頭。レースは rid の昇順、その中は馬番の昇順"""
    rid: np.ndarray
    num: np.ndarray
    day: np.ndarray
    rk: np.ndarray
    tan: np.ndarray
    fuku: np.ndarray
    q: np.ndarray                                       # 10分前の市場確率


@dataclass
class Pred:
    rid: np.ndarray
    num: np.ndarray
    p: np.ndarray
    top: np.ndarray                                     # ◎なら1
    ms: float | None = None                             # 1レースの推論時間（中央値・ミリ秒）
    odds: bool = False                                  # オッズを使った予測か


@dataclass
class Verdict:
    result: str
    reason: str
    warn: list = field(default_factory=list)
    detail: dict = field(default_factory=dict)


def seg(rid):
    st = np.flatnonzero(np.r_[True, rid[1:] != rid[:-1]])
    return st, np.repeat(np.arange(len(st)), np.diff(np.r_[st, len(rid)]))


def aligned(x, t):
    """形式の検査。合っていれば結果と同じ並びにした (確率, ◎)、だめなら理由の文字列"""
    n = len(x.rid)
    if not (len(x.num) == len(x.p) == len(x.top) == n):
        return "列の長さが違う"
    o = np.lexsort((x.num, x.rid))
    rid, num, p, top = x.rid[o], x.num[o], np.asarray(x.p, float)[o], np.asarray(x.top)[o] > 0
    if ((rid[1:] == rid[:-1]) & (num[1:] == num[:-1])).any():
        return "同じ馬が重複している"
    if n != len(t.rid) or (rid != t.rid).any() or (num != t.num).any():
        return "レースまたは馬の集合が基準と一致しない"
    if not np.isfinite(p).all() or (p <= 0).any():
        return "確率が正でない馬がいる"
    st, _ = seg(rid)
    if (np.abs(np.add.reduceat(p, st) - 1) >= 1e-6).any():
        return "確率の合計が1でないレースがある"
    if (np.add.reduceat(top.astype(int), st) != 1).any():
        return "◎が1頭でないレースがある"
    return p, top


def win_loss(p, t):
    """1レースの損失 −ln p(勝ち馬)。同着は平均"""
    st, _ = seg(t.rid)
    w = t.rk == 1
    return -np.add.reduceat(np.where(w, np.log(p), 0), st) / np.add.reduceat(w.astype(float), st)


class Boot:
    """開催日単位の取り直し。引き方は種で固定"""

    def __init__(self, day, n=NBOOT, seed=SEED):
        self.i = np.unique(day, return_inverse=True)[1]
        k = self.i.max() + 1
        self.w = np.random.default_rng(seed).multinomial(k, np.full(k, 1 / k), n).astype(np.float32)
        self.c = np.bincount(self.i).astype(float)
        self.m = self.w @ self.c

    def ci(self, x):
        q = self.w @ np.bincount(self.i, x) / self.m
        return [float(np.mean(x)), float(np.percentile(q, 2.5)), float(np.percentile(q, 97.5))]


def judge(base, cand, t, boot=None, loss=win_loss, roi=True):
    st, _ = seg(t.rid)
    b = aligned(base, t)
    if isinstance(b, str):
        raise ValueError("基準の予測が壊れている: " + b)
    c = aligned(cand, t)
    if isinstance(c, str):
        return Verdict("無効", c)
    boot = boot or Boot(t.day[st])
    lb, lc = loss(b[0], t), loss(c[0], t)
    acc = boot.ci(lc - lb)
    d = {"レース": len(st), "損失 基準": float(lb.mean()), "損失 候補": float(lc.mean()), "損失の差": acc}
    warn = []
    if loss is win_loss:
        gap = float(win_loss(t.q, t).mean() - lc.mean())
        d["市場との差"] = -gap
        if gap >= LEAK[cand.odds]:
            warn.append(f"未来情報の混入の疑い: 市場より損失が {gap:.3f} 良すぎる")
    if roi:
        for nm, pay in (("単", t.tan), ("複", t.fuku)):
            x, y = pay[c[1]].astype(float), pay[b[1]].astype(float)
            d[nm + " 基準"], d[nm + " 候補"], d[nm + "の差"] = float(y.mean()), float(x.mean()), boot.ci(x - y)
    if acc[1] > 0:
        return Verdict("不採用", "対数損失が基準より悪い", warn, d)
    if acc[2] >= 0:
        return Verdict("差なし", "対数損失の差が測れない（捨てる）", warn, d)
    if roi:
        for nm in ("単", "複"):
            if d[nm + " 候補"] < d[nm + " 基準"]:
                return Verdict("不採用", f"{nm}勝の回収率が基準を下回る", warn, d)
    if warn:
        return Verdict("人間の判断", "正確さは通ったが、混入の疑いがある", warn, d)
    if base.ms is None or cand.ms is None:
        warn.append("速度は未測定")
    elif cand.ms > 2 * base.ms:
        return Verdict("人間の判断", "推論時間が基準の2倍を超える", warn, d)
    return Verdict("採用", "正確さ・回収率とも基準以上", warn, d)
