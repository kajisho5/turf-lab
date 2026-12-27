# -*- coding: utf-8 -*-
"""表を何年まで作るか。ふつうは2022年まで（nardata/）。最終試験（PREREG_benter_final_20261227.md）の時だけ
環境変数 BENTER_END=2026 で伸ばし、別のフォルダ nardata/to2026/ に置く。2022年までの表には触らない。
"""
import os

END = os.environ.get("BENTER_END", "2022")
WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nardata", *([] if END == "2022" else ["to" + END]))
os.makedirs(WORK, exist_ok=True)
