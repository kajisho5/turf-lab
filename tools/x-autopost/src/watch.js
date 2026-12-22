/* 中央の2条件の記録（2026-12-22・決まりは backtest/PREREG_watch2_20261222.md）
   投稿しない・予想にも使わない。終わったレースの結果と馬柱を見て、条件に合った馬と単勝の払戻を残すだけ。
   中央のページは平日なら直接取れるので、平日の 10:00〜14:50 に、終わった開催日を少しずつ見る。
   記録は xpost_log の w2:<日付>（rids＝その日の全レース、done＝見終わったレース、hits＝条件に合った馬）。 */
import { HITS_DDL, parseResult } from "./hits.js";
import { listRids, isCard, isPaidResult, via, cardURL } from "./warm.js";
export const WATCH_FROM = "20261116";   // これより前は PC の JV-Link データで測る
const BACK_DAYS = 45, MAX = 12, BUDGET_MS = 120e3;
const JRA = ["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"];
const jstAt = ms => new Date(Number(ms) + 9 * 3600e3);
const ymd = d => d.toISOString().slice(0, 10).replace(/-/g, "");
const txt = s => String(s || "").replace(/<[^>]*>/g, "").replace(/&nbsp;|&#160;/g, " ").trim();
export function watchSlot(ms) { const j = jstAt(ms), w = j.getUTCDay(), h = j.getUTCHours(); return j.getUTCMinutes() % 10 === 0 && w >= 1 && w <= 5 && h >= 10 && h < 15; }
/** 芝/ダ/障・距離・馬場。読めなければ null */
export function raceCond(html) {
  const s = txt((String(html).match(/<div class="RaceData01">([\s\S]*?)<\/div>/) || [])[1]);
  const a = s.match(/(芝|ダ|障)[^\d]*(\d{3,4})m/), b = s.match(/(?:馬場:|\/\s*)(良|稍重|稍|重|不良|不)(?=\s|$)/);
  return a && b ? { surf: a[1], dist: +a[2], going: b[1] } : null;
}
/** 結果の表 → [{num, rank, pop}]。取消・除外（返還）は入れない */
export function runners(html) {
  return String(html).split(/<tr\s+class="[^"]*HorseList/).slice(1).map(b => {
    const rank = txt((b.match(/class="Rank">([\s\S]*?)<\/div>/) || [])[1]), num = (b.match(/class="Num Txt_C">\s*<div>\s*(\d+)/) || [])[1];
    const pop = (b.match(/class="OddsPeople">\s*(\d+)/) || [])[1];
    return { num, rank, pop: pop ? +pop : null };
  }).filter(x => x.num && !/取消|除外/.test(x.rank));
}
/** 馬柱 → {馬番: {name, sire, prevPop}}。前走は中央のものだけ */
export function cardHorses(html) {
  const o = {};
  String(html).split(/<tr\s+class="[^"]*HorseList/).slice(1).forEach(b => {
    const num = (b.match(/class="Waku"[^>]*>\s*(\d+)/) || [])[1]; if (!num || o[num] || !/class="Horse01/.test(b)) return;   // ページの下に、馬名の無い別の表がある
    let prevPop = null;
    for (const p of b.split(/<td class="Past/).slice(1)) {
      const d1 = txt((p.match(/class="Data01">([\s\S]*?)<\/div>/) || [])[1]);
      if (!JRA.some(v => d1.includes(v)) || /取|除/.test(txt((p.match(/class="Num">([\s\S]*?)<\/span>/) || [])[1]))) continue;
      const m = txt((p.match(/class="Data03">([\s\S]*?)<\/div>/) || [])[1]).match(/(\d+)人/); prevPop = m ? +m[1] : null; break;
    }
    o[num] = { sire: txt((b.match(/class="Horse01[^"]*">([\s\S]*?)<\/div>/) || [])[1]), name: txt((b.match(/class="Horse02">[\s\S]*?<a[^>]*>([\s\S]*?)<\/a>/) || [])[1]), prevPop };
  });
  return o;
}
/** 1レース分。条件に合った馬の記録を返す */
export function matchRace(rid, resultHtml, cardHtml) {
  const c = raceCond(resultHtml), pay = parseResult(resultHtml);
  if (!c || !pay) throw new Error(`結果が読めない ${rid}`);
  if (c.going !== "良" || c.surf === "障") return [];
  const hs = cardHorses(cardHtml), out = [], rs = runners(resultHtml);
  if (rs.length < 3 || !Object.keys(pay.tan).length) throw new Error(`着順か払戻が読めない ${rid}`);   // 黙って「該当なし」にしない
  for (const r of rs) {
    const h = hs[r.num]; if (!h || !h.sire) throw new Error(`馬柱に馬がいない ${rid} ${r.num}番`);
    const add = k => out.push({ k, rid, num: r.num, name: h.name, rank: r.rank, pop: r.pop, tan: pay.tan[r.num] || 0 });
    if (h.sire === "シニスターミニスター" && c.dist >= 1601 && c.dist <= 1900) add("A");
    if (h.sire === "キズナ" && h.prevPop >= 4 && h.prevPop <= 6) add("B");
  }
  return out;
}
export async function runWatch(env, ms, { sleep, max = MAX } = {}) {
  if (!watchSlot(ms) || !env.DB) return null;
  const wait = sleep || (t => new Promise(r => setTimeout(r, t))), t0 = Date.now();
  await env.DB.prepare(HITS_DDL).run();
  const rows = ((await env.DB.prepare("SELECT k, body FROM xpost_log WHERE k LIKE 'w2:%'").all()) || {}).results || [];
  const seen = {}; rows.forEach(r => { try { seen[r.k.slice(3)] = JSON.parse(r.body); } catch {} });
  let date = null, st = null;
  for (let i = BACK_DAYS; i >= 1; i--) {
    const d = ymd(new Date(jstAt(ms).getTime() - i * 86400e3)), s = seen[d];
    if (d < WATCH_FROM || (s && (s.none || (s.rids.length && s.done.length >= s.rids.length)))) continue;
    if (!date || (seen[date].tries || 0) > ((s && s.tries) || 0)) { date = d; st = s || { rids: [], done: [], hits: [], tries: 0 }; seen[d] = st; }   // 詰まった日があっても、試した回数の少ない日から進む
  }
  if (!date) return null;
  st.tries = (st.tries || 0) + 1; st.err = null;
  const save = () => env.DB.prepare("INSERT OR REPLACE INTO xpost_log(k,date,mode,tweet_id,body,ts) VALUES(?,?,?,?,?,?)").bind(`w2:${date}`, date, "jra", null, JSON.stringify(st), Date.now()).run();
  if (!st.rids.length) {
    const r = await via(`https://race.netkeiba.com/top/race_list_sub.html?kaisai_date=${date}`);
    st.rids = listRids(r.text);
    if (!st.rids.length && r.ok && st.tries >= 2 && ![0, 6].includes(new Date(Date.UTC(+date.slice(0, 4), +date.slice(4, 6) - 1, +date.slice(6))).getUTCDay())) st.none = 1;   // 平日で2回とも無ければ開催なし
    if (!st.rids.length) { await save(); return { date, list: false, none: !!st.none }; }
  }
  let got = 0;
  for (const rid of st.rids.filter(x => !st.done.includes(x)).slice(0, max)) {
    if (Date.now() - t0 > BUDGET_MS) break;
    await wait(1000);
    const r = await via(`https://race.netkeiba.com/race/result.html?race_id=${rid}`);
    if (!isPaidResult(r)) { st.err = `結果なし ${rid}`; continue; }
    try {
      const c = raceCond(r.text); let card = "";
      if (!c || (c.going === "良" && c.surf !== "障")) {
        const q = await via(cardURL(rid)); if (!isCard(q)) { st.err = `馬柱なし ${rid}`; continue; } card = q.text;
      }
      st.hits.push(...matchRace(rid, r.text, card)); st.done.push(rid); got++;
    } catch (e) { st.err = String(e && e.message || e); }
  }
  await save();
  return { date, races: st.rids.length, done: st.done.length, got, hits: st.hits.length, err: st.err };
}
