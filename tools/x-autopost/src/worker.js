/* =====================================================================
   カジ競馬 X自動投稿  —  Cloudflare Worker
   ---------------------------------------------------------------------
   PC不要・窓なしで、毎日 X に自動投稿する。
     朝 8:00(JST) 予想:  各場の予想カード画像（4枚/ツイートで分割）
     夜 21:30(JST) 結果: ①的中まとめ ②回収率です＋画像2 ③段階別成績 ④答え合わせ

   仕組み:
     Browser Rendering でヘッドレスChromeを起動し、legacyの tweet.html を
       ?auto=morning|evening&mode=nar|jra で開く → ページが window.__autoOut に
       「投稿ぶんの text＋画像(dataURL)」を出す（tweet.html側に実装済み）。
     それを読み取り、X API(OAuth1.0a: 画像アップロード v1.1 + 投稿 v2)で
     スレッドとして投稿する。

   ★安全設計★
     - DRYRUN=1 の間は【投稿しない】。/run?...&dry=1 で内容(text/画像枚数)だけ確認できる。
     - 予想はオッズ前・公開後不変。狙い目は朝の保存信頼度基準（tweet.html側で担保）。
     - 秘密情報は Worker secret（X_*）。コードに鍵は書かない。

   ルート:
     GET /run?kind=morning|evening&key=<TRIGGER_KEY>[&dry=1][&mode=nar|jra]
         手動実行/テスト。dry=1 なら投稿せず要約JSONを返す。
     cron: 23:30 UTC=朝8:30 / 13:30 UTC=夜22:30 / 21:30 UTC=朝の前の点検6:30（wrangler.toml）。どの回かは動いた時刻で決める
   ===================================================================== */

import puppeteer from "@cloudflare/puppeteer";

import { toThread, mergePosts, MAX_MEDIA } from "./posts.js";
import { runHits, rememberMorning } from "./hits.js";
import { runGrades, saveGrades } from "./grade.js";
import { wakeDeploy, tokenDaysLeft } from "./wake.js";
import { runWatch } from "./watch.js";
import { runWarm, runWarmNext, runWarmResults } from "./warm.js";
import { saveManual, missingList } from "./manual.js";
import { saveCard } from "./card.js";
import { STEPS, loadStage, saveStage, listStages, running, storedPredictions, storedResults, gateFetch, gateGen, saveGen, loadGen, queueJob, runJobs, listJobs, earlyFetchTime, isNoRace } from "./stages.js";
import { jst, isRehearsalTime, retryKind, stateOf, markStart, saveState, loadState, runRetry, rehearsal, runLate, runAsk, queueAsk, errsOf, weeklyTarget, claimWeekly, weeklyDone } from "./guard.js";
const MODES = ["nar", "jra"];               // 中央は開催が無ければ0件で自然にスキップ
/* ★2026-10-29★ Cloudflare上の初回ドライランで朝だけ500になった（夜は成功）。
   朝は全場予想（runAll）を回すので手元で90秒、Cloudflare上ではさらに長くかかり、待ち時間150秒を超えていた見込み
   （ダッシュボードの実行時間P90=249秒）。待ちを7分に延ばし、ブラウザが無操作で閉じないよう keep_alive を付け、
   途中で失敗しても500にせずモード単位のエラーとして返す（何が起きたかを結果に残す）。 */
const RENDER_TIMEOUT_MS = 420000;           // __autoOut 待ちの上限（朝の全場予想がCloudflare上で数分かかる）
const KEEP_ALIVE_MS = 600000;               // ブラウザを無操作で閉じない時間（既定60秒では足りない）

/** 動いた時刻（ミリ秒）から朝/夜を決める。日本時間の 4:00〜13:59 に動いたら朝の予想、それ以外は夜の結果 */
const MONTHLY_CRON = "0 0 1 * *";       // 月間まとめ（毎月1日 9:00 日本時間）。wrangler.toml の crons と同じ文字列
const HITS_CRON = "*/10 0-14,20-23 * * *";    // ★勝負の的中速報＋失敗した回のやり直し（日本時間 9:00〜23:50 の10分おき）。wrangler.toml の crons と同じ文字列
const MAIN_CRONS = ["30 21,23 * * *", "30 13 * * *"];   // 朝の前の点検＋朝の予想／夜の結果。wrangler.toml の crons と同じ文字列
const WAKE_CRON = "40 19,20 * * *";     // 毎朝のデータ更新を起こす（日本時間 4:40・5:40）。wrangler.toml の crons と同じ文字列。src/wake.js
const KEYCHECK_CRON = "22 3 * * *";   // 鍵の確認用の臨時の時刻（UTC）。使う時だけ wrangler.toml の crons に足す

/** 動いた時刻（ミリ秒）の、日本時間で見た「前の月」を YYYYMM で返す */
export function prevMonth(ms) {
  const j = new Date((Number(ms) || Date.now()) + 9 * 3600 * 1000);
  const d = new Date(Date.UTC(j.getUTCFullYear(), j.getUTCMonth() - 1, 1));
  return `${d.getUTCFullYear()}${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

export function kindForTime(ms) {
  const h = new Date((Number(ms) || Date.now()) + 9 * 3600 * 1000).getUTCHours();
  return (h >= 4 && h < 14) ? "morning" : "evening";
}

export default {
  async scheduled(event, env, ctx) {
    // 動いた時刻（日本時間）で朝/夜を決める。cron の文字列には頼らない
    // （以前は "0 23 * * *" と完全一致した時だけ朝だったので、時刻をずらすと朝の回が夜扱いになった）
    // 鍵の確認だけ（投稿しない・画像も作らない）。wrangler.toml に KEYCHECK_CRON と同じ時刻を臨時で足した時だけ動く。
    // Xに「自分は誰か」を聞くだけで、結果（OK/NG とXの返答の番号）をメールで知らせる。鍵の値は出さない
    if (event.cron === KEYCHECK_CRON) {
      ctx.waitUntil((async () => {
        let line = "";
        try {
          const url = "https://api.twitter.com/2/users/me";
          const res = await fetch(url, { headers: { Authorization: await oauthHeader(env, "GET", url, {}) } });
          const body = (await res.text()).slice(0, 200);
          line = res.ok ? `OK（Xの返答 ${res.status}）: ${body}` : `NG（Xの返答 ${res.status}）: ${body}`;
        } catch (e) { line = "NG（通信の失敗）: " + String(e && e.message || e); }
        console.log("autopost keycheck", line);
        if (env.MAIL) await env.MAIL.send({
          to: "kajiyama@seventh-well.com",
          from: { email: "autopost@notify.seventh-well.com", name: "カジ競馬 自動投稿" },
          subject: `【鍵の確認】${line.startsWith("OK") ? "OK" : "NG"}`,
          text: "Xの鍵の確認（投稿はしていません）\n" + line + "\n",
        });
      })().catch(e => console.error("keycheck", e)));
      return;
    }
    // ★勝負の的中速報（10分おき）。朝・夜の回とは別の時刻の指定で動く
    // ★10分おきの回は「*/10 」で始まるかで見分ける（完全一致にしない）★
    //   2026-11-13 19:20 の事故: 時刻の指定を "*/10 1-13" → "*/10 0-14" に替えて公開した直後、古い指定のまま回が1つ動き、
    //   文字列が一致しないので下の「朝/夜」に落ちて、夜の答え合わせが 19:20 に投稿された。
    if (String(event.cron || "").startsWith("*/10 ")) {
      ctx.waitUntil((async () => {
        // 週間まとめ（月曜 9:10。出せなかった時だけ 12:10・15:10 にもう一度）。docs/design/X_WEEKLY_DESIGN.md
        try {
          const wk = weeklyTarget(event.scheduledTime);
          if (wk && env.DRYRUN !== "1" && !(await weeklyDone(env, wk))) {
            let r = null, err = null;
            try { r = await runWeekly(env, wk, {}); console.log("autopost weekly", JSON.stringify(r)); } catch (e) { err = e; console.error("weekly", e); }
            const m = r && r.modes && r.modes.nar;
            // 出した時と、ほんとうの失敗の時だけメール（「まだ集計が無い」は次の回に任せる。最後の 15:10 だけ知らせる）
            const last = jst(event.scheduledTime).h === 15;
            if (err || (m && (m.posted || !/no races/.test(String(m.error || "")) || last))) {
              try { await notifyMail(env, "weekly", r, err); } catch (e) { console.error("notify mail failed", String(e && e.message || e)); }
            }
          }
        } catch (e) { console.error("weekly", String(e && e.message || e)); }
        // 朝の前に、中央の開催一覧と出馬表を少しずつ取っておく（5:00〜8:20。投稿はしない。src/warm.js）
        try { const w = await runWarm(env, event.scheduledTime); if (w && (w.got || w.list === false)) console.log("autopost warm", JSON.stringify(w)); } catch (e) { console.error("warm", String(e && e.message || e)); }
        // 失敗した回のやり直し（朝 9:00・9:20／夜 22:50・23:10 の回だけ見る。src/guard.js）
        try {
          if (retryKind(event.scheduledTime) && env.DRYRUN !== "1") {
            const rr = await runRetry(env, event.scheduledTime, MODES,
              (kind, mode) => runAll(env, kind, { dry: false, only: mode, day: jst(event.scheduledTime).date }),
              (kind, r, note) => notifyMail(env, kind, r, null, note));
            if (rr && (rr.warned || (rr.run && rr.run.length))) console.log("autopost retry", JSON.stringify(rr));
          }
        } catch (e) { console.error("retry", String(e && e.message || e)); }
        // 昼の出し直し（土日に中央の朝の予想が出ていない時だけ。発走前のレースだけ出す。src/guard.js）
        try {
          if (env.DRYRUN !== "1") {
            const lr = await runLate(env, event.scheduledTime,
              (mode) => runAll(env, "morning", { dry: false, only: mode, extra: "&late=1" }),
              (kind, r, note) => notifyMail(env, kind, r, null, note));
            if (lr) console.log("autopost late", JSON.stringify(lr));
          }
        } catch (e) { console.error("late", String(e && e.message || e)); }
        // 依頼された出し直し（その場の発走前のレースだけを1回。xpost_log に ask:<日付> を置いた時だけ。src/guard.js）
        try {
          if (env.DRYRUN !== "1") {
            const ar = await runAsk(env, event.scheduledTime,
              (mode, tc, kind, d) => kind === "evening"
                ? runAll(env, "evening", { dry: false, only: mode, date: d })
                : runAll(env, "morning", { dry: false, only: mode, extra: `&late=1&onlytc=${tc}`, keep: true }),
              (kind, r, note) => notifyMail(env, kind, r, null, note));
            if (ar) console.log("autopost ask", JSON.stringify(ar));
          }
        } catch (e) { console.error("ask", String(e && e.message || e)); }
        // 手で頼まれた段階（取得・生成・投稿）を1件動かす（/stage?...&go=1 で置いた依頼。src/stages.js）
        try {
          if (env.DRYRUN !== "1") {
            const jr = await runJobs(env, event.scheduledTime,
              (j) => runAll(env, j.kind, { dry: false, only: j.mode, date: j.date, steps: j.steps, force: j.force, accept: j.accept }),
              (kind, r, note) => notifyMail(env, kind, r, null, note));
            if (jr) console.log("autopost job", JSON.stringify({ job: jr.job, ok: jr.result && jr.result.ok, error: jr.result && jr.result.error }));
          }
        } catch (e) { console.error("job", String(e && e.message || e)); }
        // 中央の先行取得（7:00・7:20・7:40・8:00）。予想を作って保存するだけ。8:30 の回はこれを使って画像を作る（作り直さない）
        try {
          const ef = earlyFetchTime(event.scheduledTime);
          if (ef && env.DRYRUN !== "1" && env.EARLY_JRA !== "0" && env.DB) {
            const d = jst(event.scheduledTime).date;
            const w = await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(`wm:${d}`).first();
            let rids = []; try { rids = (JSON.parse((w && w.body) || "{}").rids) || []; } catch {}
            const st = await loadStage(env, d, "morning", "jra");
            if (rids.length && !(st.fetch && (st.fetch.s === "ok" || st.fetch.s === "none")) && !running(st.fetch)) {
              const r = await runAll(env, "morning", { dry: false, only: "jra", steps: ["fetch"], day: d });
              const m = r && r.modes && r.modes.jra;
              console.log("autopost early-jra", JSON.stringify({ ok: m && m.ok, error: m && m.error }));
              if (ef.last && m && !m.ok) await notifyMail(env, "morning", r, null, "中央の先行取得（8:30 の回でもう一度取ります）");
            }
          }
        } catch (e) { console.error("early-jra", String(e && e.message || e)); }
        // 重賞の日の1枚（発走2時間前に単独で出す。src/grade.js）。止める時は GRADE="0"
        if (env.GRADE !== "0") {
          try {
            const g = await runGrades(env, (r, mode, date) => postCard(env, mode, date, `&type=grade&rid=${r.rid}&g=${encodeURIComponent(r.grade || "重賞")}`, null), { dry: env.DRYRUN === "1" });
            if (g.posted.length) console.log("autopost grade", JSON.stringify(g));
          } catch (e) { console.error("grade", String(e && e.message || e)); }
        }
        if (env.HITS === "1") try {
          // big＝高配当の的中（単勝1,000円以上）を画像つきの単独の投稿で出す。止める時は BIGHIT="0"
          const r = await runHits(env, (text, toId) => createTweet(env, text, [], toId), { dry: env.DRYRUN === "1",
            big: (race, mode, date, st) => postCard(env, mode, date, `&type=hit&rid=${race.rid}&st=${st.played}-${st.won}`, st.text) });
          if (r.checked || r.posted.length || r.big.length) console.log("autopost hits", JSON.stringify(r));
        } catch (e) { console.error("hits", String(e && e.message || e)); }
        // 中央の取り置き（投稿はしない。src/warm.js）。結果＝17:00〜22:20、翌日の馬柱＝12:00〜21:50。時間がかかるので最後に回す
        try { const w = await runWarmResults(env, event.scheduledTime); if (w && w.tried) console.log("autopost warm-results", JSON.stringify(w)); } catch (e) { console.error("warm-results", String(e && e.message || e)); }
        // 中央の2条件の記録（平日 10:00〜14:50。投稿も予想への反映もしない。src/watch.js）
        try { const w = await runWatch(env, event.scheduledTime); if (w) console.log("autopost watch", JSON.stringify(w)); } catch (e) { console.error("watch", String(e && e.message || e)); }
        try { const w = await runWarmNext(env, event.scheduledTime); if (w && !w.none) console.log("autopost warm-next", JSON.stringify(w)); } catch (e) { console.error("warm-next", String(e && e.message || e)); }
      })());
      return;
    }
    // 毎朝のデータ更新を起こす（4:40・5:40）。投稿はしない。起こせなかった時だけメールする
    if (event.cron === WAKE_CRON) {
      ctx.waitUntil((async () => {
        let r = null;
        try { r = await wakeDeploy(env, event.scheduledTime); } catch (e) { r = { woke: false, why: "通信の失敗: " + String(e && e.message || e) }; }
        console.log("autopost wake", JSON.stringify(r));
        const bad = !r.woke && r.why !== "もう今日ぶんに更新済み";
        if (bad && env.MAIL) await env.MAIL.send({
          to: "kajiyama@seventh-well.com",
          from: { email: "autopost@notify.seventh-well.com", name: "カジ競馬 自動投稿" },
          subject: "【⚠毎朝のデータ更新】起こせませんでした",
          text: "毎朝のデータ更新（deploy-site）を起こせませんでした。\n理由: " + (r.why || ("GitHub の返答 " + r.status + " " + (r.body || "")))
            + "\n\n手で起こす: https://github.com/kajisho5/turf-lab/actions/workflows/deploy-site.yml （右の「Run workflow」→ 緑の「Run workflow」）\n"
            + "鍵の登録: https://dash.cloudflare.com/78ef1242bb9514e7f6ccf32f9f94e744/workers/services/view/kajikeiba-autopost/production/settings\n",
        });
        // 鍵の期限が近い時は知らせる（4:40 の回だけ。21日を切ったら毎朝1通）
        if (jst(event.scheduledTime).h === 4) {
          const left = await tokenDaysLeft(env, event.scheduledTime);
          if (left != null && left < 21 && env.MAIL) await env.MAIL.send({
            to: "kajiyama@seventh-well.com",
            from: { email: "autopost@notify.seventh-well.com", name: "カジ競馬 自動投稿" },
            subject: `【⚠毎朝のデータ更新】GitHub の鍵の期限まで残り ${left} 日`,
            text: "毎朝のデータ更新を起こす鍵（GH_DISPATCH_TOKEN）の期限が近づいています。\n"
              + "作り直す: https://github.com/settings/personal-access-tokens （turf-lab-wake を開いて「Regenerate token」）\n"
              + "登録し直す: https://dash.cloudflare.com/78ef1242bb9514e7f6ccf32f9f94e744/workers/services/view/kajikeiba-autopost/production/settings\n",
          });
        }
      })().catch(e => console.error("wake", e)));
      return;
    }
    // 月間まとめ（毎月1日 9:00）。前の月の成績を1枚で出す
    if (event.cron === MONTHLY_CRON) {
      ctx.waitUntil((async () => {
        let r = null, err = null;
        try { r = await runMonthly(env, prevMonth(event.scheduledTime), { dry: env.DRYRUN === "1" }); console.log("autopost monthly", JSON.stringify(r)); }
        catch (e) { err = e; console.error("monthly", e); }
        try { await notifyMail(env, "monthly", r, err); } catch (e) { console.error("notify mail failed", String(e && e.message || e)); }
      })());
      return;
    }
    // 朝の前の点検（6:30）。投稿も予想の保存もしない。問題がある時だけメールする（src/guard.js）
    if (isRehearsalTime(event.scheduledTime) && MAIN_CRONS.includes(String(event.cron || ""))) {
      ctx.waitUntil((async () => {
        const bad = await rehearsal(env, event.scheduledTime, async () => {
          const url = "https://api.twitter.com/2/users/me";
          const res = await fetch(url, { headers: { Authorization: await oauthHeader(env, "GET", url, {}) } });
          return { ok: res.ok, status: res.status, body: (await res.text()).slice(0, 200) };
        });
        console.log("autopost rehearsal", JSON.stringify(bad));
        if (bad.length && env.MAIL) await env.MAIL.send({
          to: "kajiyama@seventh-well.com",
          from: { email: "autopost@notify.seventh-well.com", name: "カジ競馬 自動投稿" },
          subject: `【⚠朝の前の点検】問題 ${bad.length}件（8:30の投稿の前に）`,
          text: "8:30 の投稿の前の点検で問題が見つかりました（投稿はしていません）。\n\n" + bad.map(x => "・" + x).join("\n")
            + "\n\nXの鍵の登録し直し: https://dash.cloudflare.com/78ef1242bb9514e7f6ccf32f9f94e744/workers/services/view/kajikeiba-autopost/production/settings\n"
            + "記録: https://dash.cloudflare.com/78ef1242bb9514e7f6ccf32f9f94e744/workers/services/view/kajikeiba-autopost/production/observability/events\n",
        });
      })().catch(e => console.error("rehearsal", e)));
      return;
    }
    // ★朝・夜の投稿は、決まった時刻の回からしか出さない★（知らない指定・ずれた時刻の回は何もしない）
    const hm = jst(event.scheduledTime);
    const kind = (hm.h === 8 && hm.m === 30) ? "morning" : (hm.h === 22 && hm.m === 30) ? "evening" : null;
    if (!kind || !MAIN_CRONS.includes(String(event.cron || ""))) {
      console.error("autopost: 想定外の回なので何もしません", JSON.stringify({ cron: event.cron, jst: hm }));
      return;
    }
    ctx.waitUntil((async () => {
      let r = null, err = null;
      const day = hm.date;
      // 同じ日の同じ回がもう動いていたら出さない（二重投稿の防止）
      try { const st = await loadState(env, day, kind); if (st) { console.error("autopost: この回はもう動いています", day, kind, JSON.stringify(st)); return; } }
      catch (e) { console.error("loadState", String(e && e.message || e)); }
      try { await markStart(env, day, kind); } catch (e) { console.error("markStart", String(e && e.message || e)); }
      try { r = await runAll(env, kind, { dry: env.DRYRUN === "1", day }); console.log("autopost result", JSON.stringify(r)); }
      catch (e) { err = e; console.error("scheduled", kind, e); }
      // 各モードの結果を残す（失敗したモードだけ、あとの回でやり直すため）
      try { const _e = errsOf(r, MODES); await saveState(env, day, kind, Object.assign({ modes: stateOf(r, MODES), tries: 0 }, Object.keys(_e).length ? { errs: _e } : {})); } catch (e) { console.error("saveState", String(e && e.message || e)); }
      try { await notifyMail(env, kind, r, err); } catch (e) { console.error("notify mail failed", String(e && e.message || e), String(e && e.code || "")); }
    })());
  },

  async fetch(req, env) {
    const url = new URL(req.url);
    /* 手で出し直しを頼む入口（Muse などから）。go=1 が無い時は何もせず状態を見せるだけ（リンクの先読みで動かないように）。
       /redo?kind=evening&mode=jra[&date=YYYYMMDD]&key=TRIGGER_KEY&go=1 → 次の10分ごとの回で1回だけ出す（二重に出さない仕組みつき） */
    if (url.pathname.endsWith("/redo")) {
      if (!env.TRIGGER_KEY || url.searchParams.get("key") !== env.TRIGGER_KEY) return json({ error: "forbidden (key不一致)" }, 403);
      const kind = url.searchParams.get("kind") || "evening", mode = url.searchParams.get("mode"), date = url.searchParams.get("date") || undefined;
      try {
        const { date: today } = jst(Date.now()), d = date || today;
        const st = await loadState(env, d, "evening");
        const row = env.DB ? await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(`ask:${today}`).first() : null;
        if (url.searchParams.get("go") !== "1") return json({ preview: true, note: "go=1 を付けると依頼します", date: d, state: st || null, ask: row && row.body ? JSON.parse(row.body) : null });
        return json(await queueAsk(env, Date.now(), { kind, mode, date }));
      } catch (e) { return json({ error: String(e && e.message || e) }, 500); }
    }
    /* 段階ごとの確認と手動の実行（2026-11-23。src/stages.js）。
       /stage?key=K[&date=YYYYMMDD]                          … その日の段階の状態を見る（何も動かさない）
       /stage?key=K&kind=morning|evening&mode=nar|jra&step=fetch|gen|post|all[&date=][&force=1][&accept=1]&go=1
                                                             … 次の10分ごとの回で、その段階を1回動かす */
    /* 結果を手で入れる（Muse などが netkeiba から拾ったもの。src/manual.js）。投稿はしない。
       /result?key=K&date=YYYYMMDD&mode=jra                    … 結果がまだ無いレースと、入れる URL のひな形を見る
       /result?key=K&rid=…&order=5-3-12-…&tan=5:490&fuku=5:150,3:220,12:310[&umaren=…&wide=…&umatan=…&fuku3=…&tan3=…][&force=1] … 入れる */
    if (url.pathname.endsWith("/result")) {
      if (!env.TRIGGER_KEY || url.searchParams.get("key") !== env.TRIGGER_KEY) return json({ error: "forbidden (key不一致)" }, 403);
      const qo = Object.fromEntries(url.searchParams);
      try {
        if (!qo.rid) return json(await missingList(url.origin, true, qo.date || jst(Date.now()).date, qo.mode || "jra"));
        return json(await saveManual(qo));
      } catch (e) { return json({ ok: false, error: String(e && e.message || e) }, 400); }
    }
    /* 出馬表（馬柱5走）を手で入れる（Muse などが netkeiba から写したもの。src/card.js）。投稿はしない。
       /card?key=K&date=YYYYMMDD&mode=jra   … 予想が欠けている（印なし）レースを見る
       /card?key=K&rid=…&name=…&course=芝1600&going=良&post=13:20&h1=…&p1=…&h2=…&p2=…[&force=1] … 入れる
       GET の URL が長すぎる時は、同じ中身を JSON で POST してもよい */
    if (url.pathname.endsWith("/card")) {
      if (!env.TRIGGER_KEY || url.searchParams.get("key") !== env.TRIGGER_KEY) return json({ error: "forbidden (key不一致)" }, 403);
      try {
        let qo = Object.fromEntries(url.searchParams);
        if (req.method === "POST") { const b = await req.json().catch(() => null); if (b && typeof b === "object") qo = { ...qo, ...b }; }
        if (!qo.rid) {
          const d = qo.date || jst(Date.now()).date, mode = qo.mode || "jra";
          const store = await storedPredictions(env, d, mode);
          const missing = [];
          store.forEach(t => t.races.forEach(r => { if (r.rid && !r.skip && !r.pred) missing.push({ rid: r.rid, track: t.trackName, no: r.no, netkeiba: `${mode === "nar" ? "https://nar.netkeiba.com" : "https://race.netkeiba.com"}/race/shutuba_past.html?race_id=${r.rid}` }); }));
          return json({ ok: true, date: d, mode, missing, note: "missing のレースを入れたら、/stage?…&kind=morning&mode=" + mode + "&step=all&force=1&go=1 で作り直して投稿" });
        }
        return json(await saveCard(env, qo));
      } catch (e) { return json({ ok: false, error: String(e && e.message || e) }, 400); }
    }
    if (url.pathname.endsWith("/stage")) {
      if (!env.TRIGGER_KEY || url.searchParams.get("key") !== env.TRIGGER_KEY) return json({ error: "forbidden (key不一致)" }, 403);
      try {
        const g = (k) => url.searchParams.get(k) || undefined;
        const d = g("date") || jst(Date.now()).date;
        if (g("go") === "1") return json(await queueJob(env, Date.now(), { kind: g("kind"), mode: g("mode"), date: g("date"), step: g("step") || "all", force: g("force") === "1", accept: g("accept") === "1" }));
        const view = {};
        for (const kind of ["morning", "evening"]) {
          view[kind] = { all: await loadState(env, d, kind) };
          for (const mode of MODES) view[kind][mode] = await loadStage(env, d, kind, mode);
        }
        return json({ date: d, stages: view, jobs: await listJobs(env, d),
          note: "s: ok=済み / miss=欠けあり（理由は why と missing）/ fail=失敗 / none=出すものが無い / run=動いている途中 / part=途中まで投稿。go=1 で段階を動かす" });
      } catch (e) { return json({ error: String(e && e.message || e) }, 500); }
    }
    if (!url.pathname.endsWith("/run")) {
      return json({ ok: true, usage: "/run?kind=morning|evening&key=TRIGGER_KEY[&dry=1][&mode=nar|jra]  /  /redo?kind=evening&mode=nar|jra[&date=YYYYMMDD]&key=TRIGGER_KEY[&go=1]  /  /stage?key=TRIGGER_KEY[&kind=&mode=&step=fetch|gen|post|all&go=1]" });
    }
    if (!env.TRIGGER_KEY || url.searchParams.get("key") !== env.TRIGGER_KEY) {
      return json({ error: "forbidden (key不一致)" }, 403);
    }
    const kind = url.searchParams.get("kind") === "evening" ? "evening" : "morning";
    const dry = url.searchParams.get("dry") === "1" || env.DRYRUN === "1";
    const only = url.searchParams.get("mode");           // テスト用: 片モードだけ
    try {
      const res = await runAll(env, kind, { dry, only });
      return json(res);
    } catch (e) {
      return json({ error: String(e && e.message || e), stack: String(e && e.stack || "") }, 500);
    }
  },
};

/* ---------- 結果メール（成功・失敗とも。2026-10-30 ユーザー指示） ----------
   送信: Cloudflare Email Service（送信元ドメイン notify.seventh-well.com は登録済み）。
   宛先は wrangler.toml の send_email の destination_address に固定（他へは送れない）。 */
async function notifyMail(env, kind, r, err, note) {
  if (!env.MAIL) return;
  const kindLbl = (kind === "morning" ? "朝の予想" : kind === "monthly" ? "月間まとめ" : kind === "weekly" ? "週間まとめ" : "夜の結果") + (note && r ? "・やり直し" : "");
  const lines = [];
  if (note) lines.push(r ? `※${note}` : note);
  let posted = 0, failed = 0;
  if (err) { failed++; lines.push(`全体エラー: ${String(err && err.message || err)}`); }
  for (const [mode, m] of Object.entries((r && r.modes) || {})) {
    const lbl = mode === "nar" ? "地方" : "中央";
    if (m.posted && m.posted.length) {
      posted += m.posted.length;
      lines.push(`■${lbl}: ${m.posted.length}件投稿`);
      m.posted.forEach((p, i) => lines.push(`  ${i + 1}. https://x.com/kaji_keiba/status/${p.id}（画像${p.images}枚）`));
      if (m.mergeError) lines.push(`  ※1件にまとめた投稿は通らなかったので、分けて投稿しました — ${String(m.mergeError).slice(0, 200)}`);
    } else if (m.partial && m.partial.length) {
      failed++;
      lines.push(`■${lbl}: 途中まで投稿して止まりました（${m.partial.length}件）— ${String(m.error).slice(0, 200)}`);
      m.partial.forEach((p, i) => lines.push(`  ${i + 1}. https://x.com/kaji_keiba/status/${p.id}（画像${p.images}枚）`));
      lines.push("  ※二重投稿を避けるため、自動のやり直しはしません。続きは手で出してください。");
    } else if (m.error) {
      // 中央は平日に開催が無いので「レース無し」は失敗扱いにしない
      const noRace = /no races|レースがありません|0件|count":0/.test(String(m.error));
      if (!noRace) failed++;
      lines.push(`■${lbl}: ${noRace ? "開催なし" : "失敗"} — ${String(m.error).slice(0, 300)}`);
    } else {
      lines.push(`■${lbl}: 投稿なし（${(m.posts || []).length}件の素材）`);
    }
  }
  if (r && r.dry) lines.unshift("※お試しモード（Xには投稿していません）");
  if (!r && note) failed++;
  const status = failed ? "⚠失敗あり" : (posted ? "投稿OK" : "投稿なし");
  const jst = new Date(Date.now() + 9 * 3600e3).toISOString().slice(5, 16).replace("T", " ");
  await env.MAIL.send({
    to: "kajiyama@seventh-well.com",   // 必須（binding の destination_address と同じ1件）
    from: { email: "autopost@notify.seventh-well.com", name: "カジ競馬 自動投稿" },
    subject: `【${status}】${kindLbl} ${jst}`,
    text: lines.join("\n") + "\n\n記録: https://dash.cloudflare.com/78ef1242bb9514e7f6ccf32f9f94e744/workers/services/view/kajikeiba-autopost/production/observability/events\n",
  });
}

/* 朝/夜を全モード分まとめて実行。dry=true なら投稿せず要約を返す。
   ★2026-11-23 から「取得 → 確認 → 生成 → 確認 → 投稿」の段階で回す（src/stages.js）★
   extra（昼の出し直し・1つの場だけ）を付けた回だけ、今までどおりの一度に作って出す形（runAllOnce）で回す。 */
async function runAll(env, kind, opts = {}) {
  if (opts.extra || opts.keep || (kind !== "morning" && kind !== "evening")) return runAllOnce(env, kind, opts);
  return runStaged(env, kind, opts);
}

/* 段階で回す。steps＝動かす段階（省略で全部。済みの段階は飛ばして次へ）、force＝済みの取得・生成をやり直す */
async function runStaged(env, kind, { dry, only, date, day, caption, steps, force, accept } = {}) {
  const modes = only ? [only] : MODES;
  const want = steps && steps.length ? steps : STEPS;
  const summary = { kind, dry: !!dry, at: new Date().toISOString(), modes: {} };
  let browser = null;
  const getBrowser = async () => browser || (browser = await puppeteer.launch(env.BROWSER, { keep_alive: KEEP_ALIVE_MS }));
  try {
    for (const mode of modes) {
      const t0 = Date.now();
      try { summary.modes[mode] = await runModeStaged(env, getBrowser, kind, mode, { dry, date, day, caption, want, force, accept }); }
      catch (e) {
        summary.modes[mode] = { ok: false, error: String(e && e.message || e) };
        if (e && e.done && e.done.length) summary.modes[mode].partial = e.done;
      }
      summary.modes[mode].sec = Math.round((Date.now() - t0) / 1000);
    }
  } finally {
    if (browser) { try { await browser.close(); } catch (_) { /* noop */ } }
  }
  return summary;
}

async function runModeStaged(env, getBrowser, kind, mode, { dry, date, day: day0, caption, want, force, accept }) {
  const day = date || day0 || jst(Date.now()).date;   // 状態を残す日付（ページに渡す date が無い回は、動いた時刻の日付）
  const hasDB = !!env.DB;
  let st = hasDB ? await loadStage(env, day, kind, mode) : {};
  const keep = async () => { if (hasDB && !dry) await saveStage(env, day, kind, mode, st); };
  const stamp = (step, o) => { st = Object.assign({}, st, { [step]: Object.assign({ at: Date.now() }, o) }); };
  const res = { ok: false, error: null, stage: null };
  const stop = (step, why) => { res.error = why; res.stage = Object.assign({ at: step }, st); return res; };
  for (const step of STEPS) if (running(st[step])) return stop(step, `${step} の段階が動いている途中です（重ねて動かしません）`);

  /* ---- 取得 ---- */
  let fetchedNow = false;
  if (want.includes("fetch") && (force || !st.fetch || st.fetch.s !== "ok")) {
    stamp("fetch", { s: "run" }); await keep();
    const b = await getBrowser();
    const page = await renderOne(b, env, kind, mode, date, "&stage=fetch");
    if (!page.ok) {
      const none = isNoRace(page.error);
      stamp("fetch", { s: none ? "none" : "fail", why: String(page.error || "取得できなかった").slice(0, 300) }); await keep();
      return stop("fetch", none ? String(page.error) : "取得の失敗: " + String(page.error || ""));
    }
    let g;
    if (hasDB) {
      // ページが閉じたあとに保存が届くこともあるので、足りなければ少し待って数え直す
      for (let t = 0; t < 3; t++) {
        const store = await storedPredictions(env, page.date || day, mode);
        let expectRids = [], results = null;
        if (kind === "morning" && mode === "jra") {
          try { const w = await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(`wm:${page.date || day}`).first(); const j = w && w.body ? JSON.parse(w.body) : null; expectRids = (j && j.rids) || []; } catch {}
        }
        if (kind === "evening") { const rids = []; store.forEach(t => t.races.forEach(r => { if (r.pred && r.rid) rids.push(r.rid); })); results = await storedResults(env, rids); }
        g = gateFetch(kind, page, store, { expectRids, results });
        if (g.s !== "miss" || t === 2) break;
        await new Promise(r => setTimeout(r, 5000));
      }
    } else g = { s: "ok", total: 0, got: 0, missing: [], why: "データベースが無いので数えていない" };
    stamp("fetch", { s: g.s, total: g.total, got: g.got, missing: (g.missing || []).slice(0, 40), why: g.why || null }); await keep();
    if (g.s === "none") return stop("fetch", "no races（" + (g.why || "") + "）");
    if (g.s !== "ok") return stop("fetch", `取得の確認で止めました: ${g.why}。欠け: ${(g.missing || []).slice(0, 8).join("、")}${(g.missing || []).length > 8 ? " ほか" : ""}`);
    fetchedNow = true;
  }
  /* 欠けを承知で先に進める（手で頼んだ時だけ。accept=1）。欠けの中身は記録に残したまま */
  if (accept && st.fetch && st.fetch.s === "miss" && (want.includes("gen") || want.includes("post"))) {
    stamp("fetch", Object.assign({}, st.fetch, { s: "ok", accepted: 1, why: "欠けを承知で手で通した: " + (st.fetch.why || "") })); await keep();
  }
  if (!want.includes("gen") && !want.includes("post")) { res.ok = true; res.stage = st; return res; }
  if (!st.fetch || st.fetch.s !== "ok") return stop("gen", st.fetch && st.fetch.s === "none" ? "no races（" + (st.fetch.why || "") + "）" : "取得が済んでいないので生成しません");

  /* ---- 生成 ---- */
  let out = null;
  if (want.includes("gen") && (force || fetchedNow || !st.gen || st.gen.s !== "ok")) {
    stamp("gen", { s: "run" }); await keep();
    const b = await getBrowser();
    out = await renderOne(b, env, kind, mode, date, kind === "morning" ? "&stage=gen" : "");
    let expectCards = 0;
    if (kind === "morning" && hasDB) { try { expectCards = (await storedPredictions(env, day, mode)).filter(t => t.races.length).length; } catch {} }
    const g = gateGen(kind, out, { expectCards });
    if (g.s !== "ok") {
      stamp("gen", { s: isNoRace(g.why) ? "none" : g.s, why: String(g.why).slice(0, 300) }); await keep();
      return stop("gen", isNoRace(g.why) ? g.why : "生成の確認で止めました: " + g.why);
    }
    if (hasDB && !dry) {
      try { await saveGen(env, day, kind, mode, out); }
      catch (e) { stamp("gen", { s: "fail", why: String(e && e.message || e).slice(0, 300) }); await keep(); return stop("gen", "生成物を保存できない: " + String(e && e.message || e)); }
    }
    stamp("gen", { s: "ok", images: g.images, posts: g.posts }); await keep();
  }
  if (!want.includes("post")) { res.ok = true; res.stage = st; return res; }
  if (!out) {
    if (!st.gen || st.gen.s !== "ok") return stop("post", "生成が済んでいないので投稿しません");
    out = hasDB ? await loadGen(env, day, kind, mode) : null;
    if (!out) return stop("post", "保存した生成物が読めないので投稿しません（生成をやり直してください）");
  }

  /* ---- 投稿 ---- */
  const thread = toThread(kind, mode, out, caption);
  const one = mergePosts(thread, kind === "evening" ? out.caption : null);
  const posts = one ? [one] : thread;
  Object.assign(res, { ok: true, posts: posts.map(p => ({ text: p.text, images: p.images.length })) });
  if (dry || !posts.length) { res.stage = st; return res; }
  if (st.post && (st.post.s === "ok" || st.post.s === "part")) return stop("post", "もう投稿しています（二重には出しません）");
  if (hasDB && kind === "morning") {
    const m = await env.DB.prepare("SELECT tweet_id FROM xpost_log WHERE k=?").bind(`m:${out.date || day}:${mode}`).first();
    if (m && m.tweet_id) { stamp("post", { s: "ok", ids: [m.tweet_id], why: "朝の投稿の記録がすでにある" }); await keep(); return stop("post", "もう投稿しています（朝の投稿の記録がある）"); }
  }
  stamp("post", { s: "run" }); await keep();
  let r;
  try {
    try { r = await postThread(env, posts); }
    catch (e) {
      if (!one || (e && e.done && e.done.length)) throw e;
      res.mergeError = String(e && e.message || e);
      console.error("merged post failed, falling back to thread", res.mergeError);
      r = await postThread(env, thread);
    }
  } catch (e) {
    const done = (e && e.done) || [];
    stamp("post", { s: done.length ? "part" : "fail", ids: done.map(x => x.id), why: String(e && e.message || e).slice(0, 300) }); await keep();
    if (kind === "morning" && done[0] && done[0].id) { try { await rememberMorning(env, out.date || day, mode, done[0].id); } catch (_) { /* noop */ } }
    if (e && typeof e === "object") e.date = out.date;
    throw e;
  }
  res.posted = r;
  stamp("post", { s: "ok", ids: r.map(x => x.id) }); await keep();
  if (kind === "morning" && r && r[0] && r[0].id) {
    try { await rememberMorning(env, out.date || day, mode, r[0].id); } catch (e) { console.error("rememberMorning", String(e && e.message || e)); }
    if (out.grades && out.grades.length) {
      try { await saveGrades(env, out.date || day, mode, out.grades); res.grades = out.grades.length; } catch (e) { console.error("saveGrades", String(e && e.message || e)); }
    }
  }
  res.stage = st;
  return res;
}

/* 今までどおり、1回ページを開いて作って出す（昼の出し直し・1つの場だけの出し直しで使う） */
async function runAllOnce(env, kind, { dry, only, date, caption, extra, keep } = {}) {
  const modes = only ? [only] : MODES;
  const browser = await puppeteer.launch(env.BROWSER, { keep_alive: KEEP_ALIVE_MS });
  const summary = { kind, dry: !!dry, at: new Date().toISOString(), modes: {} };
  try {
    for (const mode of modes) {
      const t0 = Date.now();
      try {
        const out = await renderOne(browser, env, kind, mode, date, extra);
        const thread = out.ok ? toThread(kind, mode, out, caption) : [];
        const one = mergePosts(thread, kind === "evening" ? out.caption : null);   // 1件にまとめた形（まとめられない時は null）
        const posts = one ? [one] : thread;
        summary.modes[mode] = { ok: out.ok, error: out.error || null, sec: Math.round((Date.now() - t0) / 1000),
          posts: posts.map(p => ({ text: p.text, images: p.images.length })) };
        if (!dry && posts.length) {
          let r;
          try {
            try { r = await postThread(env, posts); }
            catch (e) {
              // 1件にまとめた投稿をXが受け付けなかった（画像の枚数・文の長さなど）→ 今までどおり分けて出す
              if (!one) throw e;
              summary.modes[mode].mergeError = String(e && e.message || e);
              console.error("merged post failed, falling back to thread", summary.modes[mode].mergeError);
              r = await postThread(env, thread);
            }
          } catch (e) { if (e && typeof e === "object") e.date = out.date; throw e; }
          summary.modes[mode].posted = r;
          // 朝の投稿のIDを覚えておく（的中速報をこの投稿への返信で出すため）。失敗しても投稿は成功のまま
          if (kind === "morning" && !keep && r && r[0] && r[0].id) {   // keep＝朝の投稿の記録を書き換えない（1つの場だけの出し直し）
            try { await rememberMorning(env, out.date, mode, r[0].id); } catch (e) { console.error("rememberMorning", String(e && e.message || e)); }
            // その日の重賞を覚えておく（発走2時間前に1枚出す用）。失敗しても朝の投稿は成功のまま
            if (out.grades && out.grades.length) {
              try { await saveGrades(env, out.date, mode, out.grades); summary.modes[mode].grades = out.grades.length; } catch (e) { console.error("saveGrades", String(e && e.message || e)); }
            }
          }
        }
      } catch (e) {
        summary.modes[mode] = { ok: false, error: String(e && e.message || e), sec: Math.round((Date.now() - t0) / 1000) };
        // 途中まで投稿できていた分（スレッドの何件目かで止まった）。やり直すと二重になるので記録しておく
        if (e && e.done && e.done.length) {
          summary.modes[mode].partial = e.done;
          if (kind === "morning" && e.done[0].id && e.date) { try { await rememberMorning(env, e.date, mode, e.done[0].id); } catch (_) { /* noop */ } }
        }
      }
    }
  } finally {
    try { await browser.close(); } catch (_) { /* 既に閉じていても結果は返す */ }
  }
  return summary;
}

/* 月間まとめ: tweet.html?auto=monthly&ym=YYYYMM を開いて画像1枚を投稿する。500レース未満の月は投稿しない（ページ側が断る） */
async function runMonthly(env, ym, { dry } = {}) {
  const browser = await puppeteer.launch(env.BROWSER, { keep_alive: KEEP_ALIVE_MS });
  const summary = { kind: "monthly", ym, dry: !!dry, at: new Date().toISOString(), modes: {} };
  try {
    const out = await renderOne(browser, env, "monthly", "nar", null, `&ym=${ym}`);
    const posts = (out.ok && out.image) ? [{ text: out.text || "", images: [out.image] }] : [];
    summary.modes.nar = { ok: out.ok, error: out.error || null, posts: posts.map(p => ({ text: p.text, images: p.images.length })) };
    if (!dry && posts.length) summary.modes.nar.posted = await postThread(env, posts);
  } finally {
    try { await browser.close(); } catch (_) { /* noop */ }
  }
  return summary;
}

/* 週間まとめ: tweet.html?auto=weekly&wk=YYYYMMDD（先週の月曜）を開いて画像1枚を投稿する。
   150レース未満の週・日曜ぶんの結果がまだ無い週はページ側が断る（投稿しない）。投稿の直前に印を付けて二重投稿を防ぐ */
async function runWeekly(env, wk, { dry } = {}) {
  const browser = await puppeteer.launch(env.BROWSER, { keep_alive: KEEP_ALIVE_MS });
  const summary = { kind: "weekly", wk, dry: !!dry, at: new Date().toISOString(), modes: {} };
  try {
    const out = await renderOne(browser, env, "weekly", "nar", null, `&wk=${wk}`);
    const posts = (out.ok && out.image) ? [{ text: out.text || "", images: [out.image] }] : [];
    summary.modes.nar = { ok: out.ok, error: out.error || null, posts: posts.map(p => ({ text: p.text, images: p.images.length })) };
    if (!dry && posts.length && await claimWeekly(env, wk)) summary.modes.nar.posted = await postThread(env, posts);
  } finally {
    try { await browser.close(); } catch (_) { /* noop */ }
  }
  return summary;
}

/* 1レースだけの1枚（高配当の的中・重賞）を作って単独で投稿し、投稿IDを返す。
   画像が作れなかった時: fallbackText があれば文だけで出す。無ければ投稿しない（エラーにする） */
async function postCard(env, mode, date, extra, fallbackText) {
  const browser = await puppeteer.launch(env.BROWSER, { keep_alive: KEEP_ALIVE_MS });
  let out;
  try { out = await renderOne(browser, env, "card", mode, date, extra); }
  finally { try { await browser.close(); } catch (_) { /* noop */ } }
  const ok = out && out.ok && out.image;
  if (!ok && !fallbackText) throw new Error("card: " + String(out && out.error || "画像が作れなかった"));
  const r = await postThread(env, [{ text: ok ? (out.text || fallbackText || "") : fallbackText, images: ok ? [out.image] : [] }]);
  return r[0].id;
}

/* tweet.html を1枚開いて window.__autoOut を回収 */
async function renderOne(browser, env, kind, mode, date, extra) {
  const page = await browser.newPage();
  try {
    const u = `${env.TWEET_URL}?auto=${kind}&mode=${mode}` + (date ? `&date=${date}` : "") + (extra || "");
    await page.goto(u, { waitUntil: "domcontentloaded", timeout: 90000 });
    /* ★待ち方（2026-12-13）★ waitForFunction で長く待つと、ブラウザとのやり取り1回の上限（約3分）で
       「Runtime.callFunctionOn timed out」になって落ちる。中央の結果は中継で1件10秒ほどかかり、30レースで5分を超える。
       短い問い合わせを2秒おきに繰り返して、全体で RENDER_TIMEOUT_MS まで待つ。 */
    const t0 = Date.now();
    let out = null;
    while (Date.now() - t0 < RENDER_TIMEOUT_MS) {
      out = await page.evaluate(() => (window.__autoOut && (window.__autoOut.ok === true || window.__autoOut.ok === false)) ? window.__autoOut : null);
      if (out) break;
      await new Promise(r => setTimeout(r, 2000));
    }
    if (!out) return { ok: false, error: `${Math.round(RENDER_TIMEOUT_MS / 60000)}分待っても終わらない` };
    return out;
  } catch (e) {
    return { ok: false, error: String(e && e.message || e) };
  } finally {
    try { await page.close(); } catch (_) { /* noop */ }
  }
}

/* ---------- X 投稿（OAuth1.0a）。posts が1件なら1投稿、複数ならスレッド ----------
   2026-11-13: Xの画像上限が4→20枚になった（API の media_ids も最大20）。まず1件にまとめて出し、
   通らなければ runAll が今までどおり4枚ずつのスレッドで出し直す。 */
async function postThread(env, posts) {
  const done = [];
  let replyTo = null;
  const up = async (p) => {
    const ids = [];
    for (const dataUrl of p.images.slice(0, MAX_MEDIA)) { const id = await uploadMedia(env, dataUrl); if (id) ids.push(id); }
    return ids;
  };
  for (const p of posts) {
    try {
      const mediaIds = await up(p);
      const id = await createTweet(env, p.text, mediaIds, replyTo);
      replyTo = id;                       // 次を同スレッドにぶら下げる
      done.push({ id, images: mediaIds.length });
    } catch (e) { if (e && typeof e === "object") e.done = done; throw e; }   // どこまで出せたかを付けて上に伝える
  }
  return done;
}

async function uploadMedia(env, dataUrl) {
  const b64 = dataUrl.split(",")[1];
  const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const url = "https://upload.twitter.com/1.1/media/upload.json";
  // media/upload は multipart。OAuth1.0aの署名は本文パラメータを含めない（oauth_* のみ）。
  const auth = await oauthHeader(env, "POST", url, {});
  const form = new FormData();
  form.append("media", new Blob([bin], { type: "image/png" }), "card.png");
  const res = await fetch(url, { method: "POST", headers: { Authorization: auth }, body: form });
  if (!res.ok) throw new Error(`media upload ${res.status}: ${(await res.text()).slice(0, 200)}`);
  const j = await res.json();
  return j.media_id_string;
}

async function createTweet(env, text, mediaIds, replyTo) {
  const url = "https://api.twitter.com/2/tweets";
  const body = { text: text || "" };
  if (mediaIds && mediaIds.length) body.media = { media_ids: mediaIds };
  if (replyTo) body.reply = { in_reply_to_tweet_id: replyTo };
  // v2 は JSON本文。OAuth1.0a署名は本文JSONを含めない（oauth_* のみ）。
  const auth = await oauthHeader(env, "POST", url, {});
  const res = await fetch(url, {
    method: "POST",
    headers: { Authorization: auth, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`tweet ${res.status}: ${(await res.text()).slice(0, 200)}`);
  const j = await res.json();
  return j.data && j.data.id;
}

/* ---- OAuth1.0a 署名（HMAC-SHA1・Web Crypto） ---- */
function pe(s) { return encodeURIComponent(s).replace(/[!*'()]/g, c => "%" + c.charCodeAt(0).toString(16).toUpperCase()); }

async function oauthHeader(env0, method, url, extraParams) {
  // 鍵は前後の空白・改行を除いて使う（PowerShell から貼ると末尾に改行が付くことがある）
  const t = v => String(v == null ? "" : v).trim();
  const env = { X_API_KEY: t(env0.X_API_KEY), X_API_SECRET: t(env0.X_API_SECRET),
                X_ACCESS_TOKEN: t(env0.X_ACCESS_TOKEN), X_ACCESS_SECRET: t(env0.X_ACCESS_SECRET) };
  const oauth = {
    oauth_consumer_key: env.X_API_KEY,
    oauth_nonce: crypto.randomUUID().replace(/-/g, ""),
    oauth_signature_method: "HMAC-SHA1",
    oauth_timestamp: String(Math.floor(Date.now() / 1000)),
    oauth_token: env.X_ACCESS_TOKEN,
    oauth_version: "1.0",
  };
  const all = { ...oauth, ...(extraParams || {}) };
  const paramStr = Object.keys(all).sort().map(k => `${pe(k)}=${pe(all[k])}`).join("&");
  const base = [method.toUpperCase(), pe(url), pe(paramStr)].join("&");
  const signingKey = `${pe(env.X_API_SECRET)}&${pe(env.X_ACCESS_SECRET)}`;
  const key = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(signingKey),
    { name: "HMAC", hash: "SHA-1" }, false, ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(base));
  const sigB64 = btoa(String.fromCharCode(...new Uint8Array(sig)));
  oauth.oauth_signature = sigB64;
  return "OAuth " + Object.keys(oauth).sort().map(k => `${pe(k)}="${pe(oauth[k])}"`).join(", ");
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj, null, 1), {
    status, headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}
