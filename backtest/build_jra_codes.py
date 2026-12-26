# -*- coding: utf-8 -*-
"""中央の騎手・調教師の番号 → 成績の索引で使っている名前（deploy/data/jra_codes.json）

netkeiba の出馬表は名前を短く書く（戸崎圭太→「戸崎圭」、松山弘平→「松山」）。索引は JV-Data の4文字の名前なので、
名前では引けず、騎手・調教師の材料がほぼ全部空になっていた（2026-12-27 に発見。12月は騎手の4%しか引けていなかった）。
番号（5桁）は両方で同じなので、番号で引く。00000（地方・海外の騎手）は番号で区別できないので入れない。
使い方: python backtest/build_jra_codes.py 元データ.txt [元データ.txt ...]
"""
import json
import os
import sys

import jra_zst

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "data", "jra_codes.json")
FROM = b"2015"                                          # これより前に引退した人は出馬表に出ない
S_YEAR = slice(11, 15)
KIND = {"j": (slice(296, 301), slice(306, 314)), "t": (slice(85, 90), slice(90, 98))}


def main():
    last = {k: {} for k in KIND}
    for p in sys.argv[1:]:
        with jra_zst.open_bin(p) as f:
            for x in f:
                if x[:2] != b"SE" or x[S_YEAR] < FROM:
                    continue
                for k, (c, n) in KIND.items():
                    code, name, day = x[c].decode("ascii", "replace"), x[n].decode("cp932", "replace").strip(" 　"), x[11:19]
                    if code.isdigit() and code != "00000" and name and day >= last[k].get(code, (b"",))[0]:
                        last[k][code] = (day, name)      # 改名した人は新しい名前
    out = {k: {c: v[1] for c, v in sorted(d.items())} for k, d in last.items()}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print({k: len(v) for k, v in out.items()}, os.path.getsize(OUT))


if __name__ == "__main__":
    main()
