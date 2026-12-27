# -*- coding: utf-8 -*-
"""買わずに予想だけを残す記録（決まりは PREREG_benter_record_20261227.md）。
記録は1行1件の追記だけ。どの行も、1つ前の行の指紋（sha256）を持つ。途中を書き換えると、その後ろの指紋が全部合わなくなる。
一番新しい指紋を、発走前に公開のリポへ残しておけば、記録そのものは非公開のままでも、あとから書き換えていないことを誰でも確かめられる。
使い方: python backtest/benter_record.py add 記録.jsonl 指紋.txt 予想.json      # 予想を足す（発走まで5分を切ったレースは入れない。同じレースは2回入れない）
        python backtest/benter_record.py check 記録.jsonl 指紋.txt              # 書き換えが無いか確かめる
        python backtest/benter_record.py score 記録.jsonl 指紋.txt 成績の元データ… [--site サイトの予想.json]   # 答え合わせ
"""
import datetime
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
JST = datetime.timezone(datetime.timedelta(hours=9))
LOOKS, LEVEL, MARGIN = (1700, 3400), 97.5, 5                      # 判断するレース数（2回）・誤差の範囲の幅・締め切り（発走の何分前）
MAIN = ("朝のAI", "いまのAI")


class Broken(Exception):
    pass


def digest(line):
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def read(path, prints):
    """記録と指紋を読んで、つながりを確かめる。1つでも合わなければ止まる"""
    L = open(path, encoding="utf-8").read().split("\n") if os.path.exists(path) else [""]
    P = [x.split(" ") for x in open(prints, encoding="utf-8").read().splitlines()] if os.path.exists(prints) else []
    if L.pop() != "":
        raise Broken("最後の行が途中で切れている")
    if len(L) != len(P):
        raise Broken(f"記録は {len(L)} 件、指紋は {len(P)} 件")
    prev, out = "0" * 64, []
    for i, (x, p) in enumerate(zip(L, P)):
        r = json.loads(x)
        if r["番号"] != i or r["前の指紋"] != prev or p[0] != str(i) or p[1] != digest(x) or p[2] != r["作った時刻"]:
            raise Broken(f"{i} 件目が合わない（書き換えか、抜け）")
        prev = p[1]
        out.append(r)
    return out, prev


def start_of(rid, hhmm):
    return datetime.datetime(int(rid[:4]), int(rid[4:6]), int(rid[6:8]), int(hhmm[:2]), int(hhmm[2:]), tzinfo=JST)


def add(path, prints, pred, now=None):
    now = now or datetime.datetime.now(JST)
    old, prev = read(path, prints)
    if old and now < datetime.datetime.fromisoformat(old[-1]["作った時刻"]):
        raise Broken("時計が前の記録より古い")
    done = {r for x in old for r in x["レース"]}
    late, again, races = [], [], {}
    for r, v in sorted(pred["レース"].items()):
        if r[:8] != pred["日"]:
            raise Broken(f"日付の違うレース: {r}")
        if r in done:
            again.append(r)
        elif now > start_of(r, pred["発走"][r]) - datetime.timedelta(minutes=MARGIN):
            late.append(r)
        else:
            races[r] = v
    if not races:
        raise Broken(f"足せるレースが無い（もう入っている {len(again)}・間に合わない {len(late)}）")
    row = {**{k: v for k, v in pred.items() if k != "レース"}, "番号": len(old), "前の指紋": prev, "作った時刻": now.astimezone(JST).isoformat(timespec="seconds"),
           "間に合わなかったレース": late, "レース": races}
    line = json.dumps(row, ensure_ascii=False, sort_keys=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")
    with open(prints, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{row['番号']} {digest(line)} {row['作った時刻']}\n")
    read(path, prints)
    return row


def results(paths):
    """確定した成績: レース → {馬番: (着順か99, 取消・除外か, 単の払戻, 複の払戻, 人気)}。平地も障害も入れる"""
    import jra_zst
    from build_jra_dataset import H_FUKU, H_TAN, blocks, num
    se, hr = {}, {}
    for p in paths:
        with jra_zst.open_bin(p) as f:
            for x in f:
                if not b"01" <= x[19:21] <= b"10":
                    continue
                r = (x[11:21] + x[25:27]).decode("ascii", "replace")
                if x[:3] == b"SE7":
                    se.setdefault(r, {})[num(x[28:30])] = (num(x[334:336]) or 99, x[331:332] in (b"1", b"2", b"3"), num(x[363:365]))
                elif x[:2] == b"HR" and x[2:3] in (b"2", b"7"):
                    hr[r] = (blocks(x, *H_TAN), blocks(x, *H_FUKU))
    return {r: {u: (f, out, hr[r][0].get(str(u), 0), hr[r][1].get(str(u), 0), pop) for u, (f, out, pop) in v.items()} for r, v in se.items() if r in hr and hr[r][0]}


def table(rows, res, names):
    """names の全部の◎がそろうレースだけ。戻り値は (日, AI × レース × [単・複・3着内], 外した理由の数)"""
    import collections
    import numpy as np
    why, day, V = collections.Counter(), [], []
    for r, top in rows:
        if any(k not in top for k in names):
            why["◎の無いAIがある"] += 1
        elif r not in res:
            why["成績がまだ無い・中止"] += 1
        elif any(top[k] not in res[r] or res[r][top[k]][1] for k in names):
            why["◎の馬が取消・除外（返還）"] += 1
        else:
            day.append(int(r[:8]))
            V.append([[res[r][top[k]][2], res[r][top[k]][3], 100.0 * (res[r][top[k]][0] <= 3)] for k in names])
    return np.array(day), np.array(V, float).reshape(len(V), len(names), 3).transpose(1, 0, 2), dict(why)


def interval(day, x, level=95.0, draws=10000):
    """開催日ごとに取り直した平均の範囲。x はレース × 列"""
    import numpy as np
    ud, di = np.unique(day, return_inverse=True)
    W = np.random.default_rng(20261227).multinomial(len(ud), np.full(len(ud), 1 / len(ud)), draws).astype(float)
    n = W @ np.bincount(di).astype(float)
    B = np.column_stack([W @ np.bincount(di, x[:, i], len(ud)) / n for i in range(x.shape[1])])
    return [[round(float(v), 2) for v in (m, *np.percentile(B[:, i], [50 - level / 2, 50 + level / 2]))] for i, m in enumerate(x.mean(0))]


def verdict(day, V):
    """決めたレース数に届いた開催日で区切って判断する。届く前は、数字を出しても判断しない"""
    import numpy as np
    out, ud = {}, np.unique(day)
    cum = np.cumsum([int((day == d).sum()) for d in ud])
    for n in LOOKS:
        if not len(cum) or cum[-1] < n:
            out[str(n)] = f"まだ（{int(cum[-1]) if len(cum) else 0} / {n} レース）"
            continue
        k = day <= ud[int(np.argmax(cum >= n))]
        d = interval(day[k], (V[0] - V[1])[k], LEVEL)
        good = d[2][1] > 0 and d[0][0] > 0 and d[1][0] > 0
        out[str(n)] = {"レース": int(k.sum()), "差［単・複・3着内］": d, "判断": "朝のAIの良さが続いている" if good else "朝のAIのほうが悪い" if d[2][2] < 0 else "まだ言えない"}
        if good or d[2][2] < 0:
            break
    return out


def score(path, prints, raws, site=None):
    rec, _ = read(path, prints)
    res = results(raws)
    rows = [(r, dict(v["◎"])) for x in rec for r, v in x["レース"].items()]
    names = list(dict.fromkeys(k for _, t in rows for k in t))
    R = {"記録したレース": len(rows), "間に合わなかったレース": sum(len(x["間に合わなかったレース"]) for x in rec)}
    day, V, why = table(rows, res, MAIN)
    R["対象レース"], R["外したレース"] = len(day), why
    if len(day):
        R["◎［単・複・3着内］"] = {k: interval(day, V[i]) for i, k in enumerate(MAIN)}
        R["判断"] = verdict(day, V)
        for k in [x for x in names if x not in MAIN]:            # 参考: ほかのAI（判断には使わない）
            d, v, _ = table(rows, res, (k, MAIN[0]))
            R.setdefault("参考: 朝のAIとの差［単・複・3着内］", {})[k] = interval(d, v[0] - v[1]) if len(d) else None
    if site:                                                     # サイトに実際に出た◎。発走前に保存されたものだけ {レース: [馬番, 保存した時刻(ミリ秒), 発走]}
        S = {r: u for r, (u, ts, hhmm) in json.load(open(site, encoding="utf-8")).items() if u and hhmm and ts / 1000 < start_of(r, hhmm.replace(":", "")).timestamp()}
        d, v, w = table([(r, {**t, **({"サイト": S[r]} if r in S else {})}) for r, t in rows], res, (MAIN[0], "サイト"))
        R["参考: サイトの◎"] = {"対象レース": len(d), "外したレース": w, "朝のAI・サイト": [interval(d, x) for x in v], "差": interval(d, v[0] - v[1])} if len(d) else {"対象レース": 0}
    return R


def main():
    a = sys.argv[1:]
    try:
        if a[0] == "add":
            r = add(a[1], a[2], json.load(open(a[3], encoding="utf-8")))
            print(r["作った時刻"], len(r["レース"]), "レースを記録。間に合わなかった", len(r["間に合わなかったレース"]))
        elif a[0] == "check":
            print("書き換えなし", len(read(a[1], a[2])[0]), "件")
        else:
            site = a[a.index("--site") + 1] if "--site" in a else None
            raws = [x for x in a[3:] if x not in ("--site", site)]
            print(json.dumps(score(a[1], a[2], raws, site), ensure_ascii=False, indent=1))
    except Broken as e:
        sys.exit(f"止めた: {e}")


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    main()
