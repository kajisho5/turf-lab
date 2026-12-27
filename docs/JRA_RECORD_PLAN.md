# 中央の「買わずに記録」を動かすための計画（まだ動かしていない）

決まりは `backtest/PREREG_benter_record_20261227.md`。ここには、動かす時に**本番や定期実行のどこを変えるか**だけを書く。
2026-12-27 の時点で、main・定期実行・サイト・パソコンの設定・倉庫の中身は何も変えていない。利用者の「はい」が要る。

## 1日の流れ（案）

| 時刻（日本時間） | どこで | 何を |
|---|---|---|
| 4:30 | パソコン（JV-Link） | 直近10日ぶんの中央のデータを取り、非公開の倉庫（R2）へ送る |
| 6:30（土・日・月） | GitHub の自動実行 | 倉庫から取り、その日の予想を作り、倉庫の記録に1行足す。指紋だけを公開のリポへ置く |
| 7:30 | GitHub の自動実行 | 6:30 に出せなかった時のやり直し。もう出してあれば何もしない |
| 月に1回 | GitHub の自動実行（手で動かす） | 確定した成績で答え合わせ。1,700レースと3,400レースに届いた時だけ判断する |

- 出走表は前の日に出る。土曜のぶんは金曜、日曜のぶんは土曜（2026年7〜8月の実物の作成日で確認）。だから朝4:30の取得で間に合う。
- 確定した成績は開催の翌日（月曜。連休なら明けの日）に出る。日曜の朝に土曜の結果は無いが、その条件で測っても予想はほとんど変わらない（`store/discovery/benter_morning.json`）。
- 1日ぶんの予想は、4コアの機械で約4分、メモリ約9GB。GitHub の機械（4コア・16GB）に収まる見込み。実際に動かしてはいない。

## 変えるところ

1. **パソコン**
   - 中央の日ごとの取得を動くようにする。`backtest/store/jra/` の日ごとのファイルが 2026-08-06 のあと無い（11/21 に手で取った1本だけ）。止まった理由は未確認で、`backtest/store/_collect.log` を見れば分かる見込み。
   - 取ったファイルを倉庫へ送る処理を、朝4:30の更新（`SWTURF_Daily`）の最後に足す。使うのは今ある `r2_sync.py`。
   - 週に1回、馬マスタ（新しくデビューした馬の血統）を取って送る。
   - 取得に使う `backtest/jvlink_dump.ps1` は、このリポに入っていない（パソコンにだけある）。パソコンが壊れると取り直せないので、動かす時に扱いを決める。
   - 金曜の夜から月曜の朝まで、パソコンの電源が入っている必要がある。
2. **倉庫（R2・非公開）**
   - 固めた木（朝のAI・A・B）と馬マスタを置く。記録のファイルを新しく作る。
3. **GitHub**
   - 自動実行のファイルを1つ、main に足す（決まった時刻の実行は main にあるものしか動かないため）。下の案。
   - 指紋を置く場所として、`jra-record` ブランチを作る。main には書かない。
4. **サイト**: 変えない。

## 止まった時
- 土日に出走表が無ければ、自動実行を失敗にする（GitHub から本人にメールが来る）。月曜は開催が無い日が多いので、出走表が無ければ何もしない。
- 成績が22日以上古い時は、予想を作らずに失敗にする。
- 出せなかったレースは記録に残り、答え合わせで両方のAIから外れる。あとから埋めない。

## 自動実行のファイルの案（まだ `.github/workflows/` には置いていない）

```yaml
name: jra-record
on:
  schedule:                       # 土・日・月の朝（開催の朝に1回。2つ目は、出せなかった時のやり直し）
    - cron: "30 21 * * 5,6,0"
    - cron: "30 22 * * 5,6,0"
  workflow_dispatch:
concurrency: jra-record
permissions:
  contents: write                 # 指紋を jra-record ブランチに足すため
jobs:
  record:
    runs-on: ubuntu-latest
    timeout-minutes: 40
    env:
      R2_ACCESS_KEY_ID: ${{ secrets.R2_ACCESS_KEY_ID }}
      R2_SECRET_ACCESS_KEY: ${{ secrets.R2_SECRET_ACCESS_KEY }}
      BENTER_TREES: /tmp/live/trees
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.13" }
      - run: pip install --quiet numpy==2.5.3 scipy==1.18.1 lightgbm==4.7.0 zstandard
      - run: |
          D=$(TZ=Asia/Tokyo date +%Y%m%d); mkdir -p /tmp/live
          python backtest/r2_sync.py get jra/raw/target_all.txt /tmp/live/target_all.txt
          python backtest/r2_sync.py get jra/raw/setup_2026.txt /tmp/live/setup_2026.txt
          python backtest/r2_sync.py getdir jra/store/ /tmp/live/store
          python backtest/r2_sync.py getdir jra/um/ /tmp/live/um
          python backtest/r2_sync.py getdir jra/record/trees/ /tmp/live/trees
          python backtest/r2_sync.py get jra/record/record.jsonl /tmp/live/record.jsonl
          git fetch origin jra-record && git worktree add /tmp/live/print jra-record
          python backtest/benter_live.py $D /tmp/live/p.json --hist /tmp/live/target_all.txt /tmp/live/setup_2026.txt --new /tmp/live/store/*.txt --um /tmp/live/um/*.txt
          python backtest/benter_record.py add /tmp/live/record.jsonl /tmp/live/print/fingerprints.txt /tmp/live/p.json
          python backtest/r2_sync.py put /tmp/live/record.jsonl jra/record/record.jsonl
          cd /tmp/live/print && git add fingerprints.txt && git commit -m "中央の記録の指紋 $D" && git push origin jra-record
```

動かす前に直すところ（案のまま入れない）: 開催の無い月曜と、もう記録してある時に失敗にしない分かれ道。倉庫に送れて指紋が送れなかった時（またはその逆）のやり直し。
