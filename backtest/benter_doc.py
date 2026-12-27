# -*- coding: utf-8 -*-
"""設計図 docs/BENTER_MODEL_DESIGN.md の材料の一覧を、benter_items.py と結果の記録から書き直す。使い方: python backtest/benter_grid.py doc"""
import json
import os
import re

import benter_grid as G
import benter_items as BI

HERE = os.path.dirname(os.path.abspath(__file__))
DOC = os.path.join(os.path.dirname(HERE), "docs", "BENTER_MODEL_DESIGN.md")
OLD = {"G1": "良くなった −0.0220", "G2": "良くなった −0.0077", "G3": "良くなった −0.0238", "G4": "差なし ＋0.0001"}
SRC = {"x": "成績", "f": "成績", "g": "成績"}
FROM = {"G4": "坂路・ウッドの調教", "X": "坂路・ウッドの調教と成績", "H": "競走馬マスタ（父・母・母父・生年月日）と成績", "O": "成績と競走馬マスタ（生産者）", "V": "成績に付いている予想の欄"}


def sg(x):
    return f"{'−' if x < 0 else '＋'}{abs(x):.4f}"


def write():
    p = os.path.join(HERE, "store", "discovery", "benter_s2c.json")
    d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    res = {}
    for a in d.get("経過", []):
        if len(a["試した"]) == 1:
            for k, v in BI.KIND.items():
                if v[0] == a["何を"]:
                    r = a["試した"][0]
                    res[k] = ("良くなった " if a["残した"] else "悪くなった " if r["差"][1] > 0 else "差なし ") + sg(r["差"][0])
    use = d.get("段階3に使う")
    now = d.get("10分前用") or d.get("いま") or "S+G1+G2+G3"
    morning = d.get("朝用") or now
    on, on2 = G.parse(morning)[0], G.parse(now)[0]
    out1 = {}
    for r in G.rows():
        if r["用途"] == "1つ抜き" and use and r["基準"] == G.key(d[use]):
            k = G.parse(r["基準"])[0] - G.parse(r["印"])[0]
            if len(k) == 1:
                out1[k.pop()] = r["差"]
    gain = {}
    if use:
        x = G.predict(d[use], G.CONF)
        G.load()
        gain = dict(zip(G.matrix(d[use])[2], x["gain"]))
    n = sum(len(v[3]) for v in BI.KIND.values())
    L = [f"種類は {len(BI.KIND)}、項目は {n}。いまの標準で入っているのは {sum(len(BI.KIND[k][3]) for k in on2)} 項目。", "",
         "| 記号 | 種類 | 項目 | いつ分かる | 元データ | 足した時の結果 | 1つだけ抜いた時の差［95%］ | 標準 |", "|---|---|---|---|---|---|---|---|"]
    for k, (nm, when, src, items) in BI.KIND.items():
        r = "いまのAIの列" if k in BI.S else OLD.get(k) or res.get(k, "未検証")
        o = out1.get(k)
        L.append(f"| {k} | {nm} | {len(items)} | {when} | {FROM.get(k, SRC[src])} | {r} | {f'{sg(o[0])}［{sg(o[1])}〜{sg(o[2])}］' if o else '—'} | "
                 f"{'入' if k in on else '入（10分前用だけ）' if k in on2 else '切'} |")
    L += ["", "- 「足した時の結果」は、勝ち馬の読みの差。マイナスが良い。G1〜G4 は2019〜2022年、調教の中身は2019〜2020年、ほかは2016〜2018年で測った。",
          "- 「1つだけ抜いた時の差」は、プラスなら、その種類が役に立っているということ（2016〜2018年）。似た材料がほかの種類にもあると、役に立っていても小さく出る。",
          "- 「重み」は、学習した木がその項目をどれだけ使ったか（全部で100）。**効果の証明ではない。** 偶然の動きに合わせて使っただけの項目にも付く。", ""]
    for k, (nm, when, _, items) in BI.KIND.items():
        L += [f"### {k} {nm}" + ("（当日だけ）" if when == BI.DAY else ""), "", "| 項目 | 中身 | 重み |", "|---|---|---|"]
        L += [f"| `{c}` | {t} | {f'{100 * gain[c]:.1f}' if c in gain else '—'} |" for c, t in items] + [""]
    s = open(DOC, encoding="utf-8").read()
    s = re.sub(r"<!-- ここから自動 -->.*<!-- ここまで自動 -->", lambda _: "<!-- ここから自動 -->\n" + "\n".join(L) + "\n<!-- ここまで自動 -->", s, flags=re.S)
    C = ["| もの | 理由 |", "|---|---|"] + [f"| {a} | {b} |" for a, b in BI.CANT]
    s = re.sub(r"<!-- 作れない -->.*<!-- 作れない終わり -->", lambda _: "<!-- 作れない -->\n" + "\n".join(C) + "\n<!-- 作れない終わり -->", s, flags=re.S)
    open(DOC, "w", encoding="utf-8").write(s)
    print("書き直した", len(BI.KIND), "種類", n, "項目")
