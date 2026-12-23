// 朝の予想の前に、中央のページ（開催一覧と出馬表）を少しずつ取っておく（2026-11-15）
// なぜ: 中央のページは、うちのサーバーから取りに行くと断られることが多い。8:30 に 36 レースぶんを一気に取りに行くと取れず、
//       11/15 は朝の予想が出なかった。サイトの中継（proxy.php）は一度取れたページを6時間は取っておき、取れなかった時にそれを返す。
//       なので 5:00〜8:20 に少しずつ取りに行っておけば、8:30 の回は取っておいたものを使える。
// 何も投稿しない。鍵も使わない。触るのは自分のサイトの中継と、進み具合の記録（xpost_log の wm:日付）だけ。
import { HITS_DDL } from "./hits.js";
import { storedPredictions, storedResults } from "./stages.js";
const SITE = "https://seventh-well.com/odds";
export const WARM_MAX = 6, WARM_GAP_MS = 3000;
const b64u = s => btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const jstParts = ms => { const j = new Date((Number(ms) || Date.now()) + 9 * 3600e3); return { h: j.getUTCHours(), m: j.getUTCMinutes(), date: j.toISOString().slice(0, 10).replace(/-/g, "") }; };
export const cardURL = rid => `https://race.netkeiba.com/race/shutuba_past.html?race_id=${rid}`;
/** 馬番まで入った馬柱ページか（枠順が決まる前のページは数えない） */
export const isCard = r => !!r.ok && r.text.length > 20000 && (r.text.match(/class="Waku"[^>]*>\s*\d/g) || []).length >= 3;
const jstDay = (ms, add = 0) => new Date((Number(ms) || Date.now()) + 9 * 3600e3 + add * 86400e3).toISOString().slice(0, 10).replace(/-/g, "");
async function prevRids(env, date) {
  try { const w = await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(`wp:${date}`).first(); return (JSON.parse((w && w.body) || "{}").rids) || []; } catch { return []; }
}
/** 取っておく回か。日本時間 5:00〜8:20 の10分おき */
export function warmSlot(ms) { const { h, m } = jstParts(ms); return m % 10 === 0 && (h >= 5 && (h < 8 || (h === 8 && m <= 20))); }
/** 一覧のページからレースの番号を拾う（重複なし・並びはそのまま） */
export function listRids(html) { return [...new Set((String(html || "").match(/race_id=(\d{12})/g) || []).map(s => s.slice(8)))]; }
/** 開催が無い日の一覧を、ほんとうに読めたか。取れなかった時や中継の空のページは「開催なし」と決めない（2026-12-23） */
export const isEmptyList = r => !!r.ok && !/^(relay|stale)/.test(r.how || "") && /block=race_list_sub/.test(r.text) && !listRids(r.text).length;
/** 今回取りに行くもの。まだのものから max 件。見はじめる場所は回ごとにずらす（同じレースで詰まり続けないように） */
export function pickWarm(rids, done, slot, max = WARM_MAX) {
  const d = new Set(done || []), left = (rids || []).filter(r => !d.has(r));
  if (!left.length) return [];
  const s = ((Number(slot) || 0) % left.length + left.length) % left.length;
  return left.slice(s).concat(left.slice(0, s)).slice(0, max);
}
export async function via(url, refresh) {
  try {
    const h = await fetch(`${SITE}/proxy.php?u=${b64u(url)}${refresh ? "&refresh=1" : ""}&_=${Date.now()}`);
    const t = h.ok ? await h.text() : "";
    return { ok: h.ok, text: t, how: (h.headers && h.headers.get && h.headers.get("x-proxy-cache")) || "" };
  } catch { return { ok: false, text: "", how: "" }; }
}
export async function runWarm(env, ms, { sleep } = {}) {
  if (!warmSlot(ms) || !env.DB) return null;
  const { date, h, m } = jstParts(ms), k = `wm:${date}`;
  const dow = new Date((Number(ms) || Date.now()) + 9 * 3600e3).getUTCDay(), weekend = dow === 0 || dow === 6 || dow === 1;   // 月曜も最後まで見る（祝日の開催がある）
  const wait = sleep || (t => new Promise(r => setTimeout(r, t)));
  await env.DB.prepare(HITS_DDL).run();
  const row = await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(k).first();
  let st = { rids: [], done: [], none: 0, tries: 0 };
  try { if (row && row.body) st = Object.assign(st, JSON.parse(row.body)); } catch {}
  if (st.none) return { date, none: true };
  const save = () => env.DB.prepare("INSERT OR REPLACE INTO xpost_log(k,date,mode,tweet_id,body,ts) VALUES(?,?,?,?,?,?)").bind(k, date, "jra", null, JSON.stringify(st), Date.now()).run();
  if (!st.rids.length) {
    const r = await via(`https://race.netkeiba.com/top/race_list_sub.html?kaisai_date=${date}`);
    const rids = listRids(r.text);
    if (isEmptyList(r)) st.tries = (st.tries || 0) + 1;
    if (rids.length) st.rids = rids;
    else if ((st.rids = await prevRids(env, date)).length) { /* 当日の一覧が取れなければ、前日に取った一覧を使う */ }
    // 土日は最後まで取りに行く（取れないのか開催が無いのかは中身では決めない。中継が空のページを返すことがある）。
    // 平日は中央の開催がほぼ無いので、3回見て無ければ今日はもう見ない
    else if (!weekend && st.tries >= 3) st.none = 1;
    await save();
    if (!st.rids.length) return { date, list: false, none: !!st.none };
    await wait(WARM_GAP_MS);
  }
  const pick = pickWarm(st.rids, st.done, h * 6 + Math.floor(m / 10));
  let got = 0;
  for (let i = 0; i < pick.length; i++) {
    if (i) await wait(WARM_GAP_MS);
    const r = await via(cardURL(pick[i]), true);
    if (isCard(r) && !/^stale/.test(r.how)) { st.done.push(pick[i]); got++; }   // 控えが返っただけなら「新しくできた」には数えない
  }
  if (got) await save();
  return { date, races: st.rids.length, done: st.done.length, tried: pick.length, got };
}

/* ---------- 前日のうちに翌日分を取っておく（2026-12-22） ----------
   中央のページは土日に直接取れなくなる（平日は取れる）。枠順は前日の午前に決まるので、前日の 12:00〜21:50 に
   翌日の一覧と馬柱を取っておき、当日の朝に取れなくてもその控えで予想を作れるようにする（中継は控えを30時間使う）。
   記録は xpost_log の wp:<翌日>。 */
export const TIME_BUDGET_MS = 150e3;   // 1回に使う時間の上限（ほかの仕事を待たせない）
export function prevSlot(ms) { const { h, m } = jstParts(ms); return m % 10 === 0 && h >= 12 && h < 22; }
export async function runWarmNext(env, ms, { sleep, max = 12 } = {}) {
  if (!prevSlot(ms) || !env.DB) return null;
  const wait = sleep || (t => new Promise(r => setTimeout(r, t)));
  const date = jstDay(ms, 1), k = `wp:${date}`, { h, m } = jstParts(ms), t0 = Date.now();
  await env.DB.prepare(HITS_DDL).run();
  const row = await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(k).first();
  let st = { rids: [], done: [], none: 0, tries: 0, how: {} };
  try { if (row && row.body) st = Object.assign(st, JSON.parse(row.body)); } catch {}
  if (st.none) return { date, none: true };
  const dow = new Date(Number(ms) + 9 * 3600e3 + 86400e3).getUTCDay(), likely = dow === 0 || dow === 6 || dow === 1;
  const save = () => env.DB.prepare("INSERT OR REPLACE INTO xpost_log(k,date,mode,tweet_id,body,ts) VALUES(?,?,?,?,?,?)").bind(k, date, "jra", null, JSON.stringify(st), Date.now()).run();
  if (!st.rids.length) {
    const r = await via(`https://race.netkeiba.com/top/race_list_sub.html?kaisai_date=${date}`);
    st.rids = listRids(r.text); if (isEmptyList(r)) st.tries++;
    if (!st.rids.length && !likely && st.tries >= 3) st.none = 1;
    await save();
    if (!st.rids.length) return { date, list: false, none: !!st.none };
  }
  const pick = pickWarm(st.rids, st.done, h * 6 + Math.floor(m / 10), max);
  let got = 0;
  for (let i = 0; i < pick.length && Date.now() - t0 < TIME_BUDGET_MS; i++) {
    if (i) await wait(1500);
    const r = await via(cardURL(pick[i]), true), how = r.how || (r.ok ? "ok" : "ng");
    st.how[how] = (st.how[how] || 0) + 1;
    if (isCard(r)) { st.done.push(pick[i]); got++; }
  }
  if (pick.length) await save();
  return { date, races: st.rids.length, done: st.done.length, tried: pick.length, got };
}

/* ---------- 夜の答え合わせの前に、結果のページを集めておく（2026-12-22） ----------
   中央の最終レースのあと 17:00〜22:20 と、夜の回のあと 23:20〜23:30。確定した結果のページは中継の側が14日取っておくので、
   22:30 の回とやり直しの回はそれを使う（取り直さない）。記録は xpost_log の wr:<日付>。 */
export function resultSlot(ms) { const { h, m } = jstParts(ms); return m % 10 === 0 && ((h >= 17 && h < 22) || (h === 22 && m <= 20) || (h === 23 && (m === 20 || m === 30))); }
export const isPaidResult = r => !!r.ok && /<tr class="Tansho">[\s\S]{0,2000}?class="Payout">\s*<span>\s*[\d,]+/.test(r.text);
export async function runWarmResults(env, ms, { sleep, max = 8 } = {}) {
  if (!resultSlot(ms) || !env.DB) return null;
  const wait = sleep || (t => new Promise(r => setTimeout(r, t)));
  const date = jstDay(ms), k = `wr:${date}`, { h, m } = jstParts(ms), t0 = Date.now();
  await env.DB.prepare(HITS_DDL).run();
  const rids = [];
  (await storedPredictions(env, date, "jra")).forEach(t => t.races.forEach(r => { if (r.pred && r.rid) rids.push(r.rid); }));
  if (!rids.length) return { date, none: true };
  const row = await env.DB.prepare("SELECT body FROM xpost_log WHERE k=?").bind(k).first();
  let st = { done: [], how: {} };
  try { if (row && row.body) st = Object.assign(st, JSON.parse(row.body)); } catch {}
  const have = await storedResults(env, rids);
  const pick = pickWarm(rids, [...st.done, ...have], h * 6 + Math.floor(m / 10), max);
  let got = 0;
  for (let i = 0; i < pick.length && Date.now() - t0 < TIME_BUDGET_MS; i++) {
    if (i) await wait(1500);
    const r = await via(`https://race.netkeiba.com/race/result.html?race_id=${pick[i]}`), how = r.how || (r.ok ? "ok" : "ng");
    st.how[how] = (st.how[how] || 0) + 1;
    if (isPaidResult(r)) { st.done.push(pick[i]); got++; }
  }
  if (pick.length) await env.DB.prepare("INSERT OR REPLACE INTO xpost_log(k,date,mode,tweet_id,body,ts) VALUES(?,?,?,?,?,?)").bind(k, date, "jra", null, JSON.stringify({ ...st, total: rids.length }), Date.now()).run();
  return { date, races: rids.length, tried: pick.length, got };
}
