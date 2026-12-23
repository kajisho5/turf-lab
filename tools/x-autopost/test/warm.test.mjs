// 朝の前に中央のページを取っておく仕組みの試験（ネットにも本物のDBにも触らない）
import { warmSlot, listRids, pickWarm, runWarm, prevSlot, runWarmNext, resultSlot, runWarmResults, isCard } from "../src/warm.js";
let ok = 0, ng = 0;
const eq = (n, a, b) => { const r = JSON.stringify(a) === JSON.stringify(b); r ? ok++ : (ng++, console.log("NG", n, JSON.stringify(a), JSON.stringify(b))); };
const J = (h, m) => Date.UTC(2026, 10, 14, h - 9, m);   // 日本時間 2026-11-14 h:m
eq("5:00 は取る回", warmSlot(J(5, 0)), true);
eq("8:20 は取る回", warmSlot(J(8, 20)), true);
eq("8:30 は取らない（朝の本番）", warmSlot(J(8, 30)), false);
eq("4:50 は取らない", warmSlot(J(4, 50)), false);
eq("昼は取らない", warmSlot(J(12, 0)), false);
eq("一覧から番号を拾う（重複なし）", listRids('a href="x?race_id=202605050401&a" b race_id=202605050402 c race_id=202605050401'), ["202605050401", "202605050402"]);
eq("まだのものだけ・件数まで", pickWarm(["a", "b", "c", "d"], ["b"], 0, 2), ["a", "c"]);
eq("見はじめる場所をずらす", pickWarm(["a", "b", "c", "d"], ["b"], 2, 2), ["d", "a"]);
eq("全部済みなら空", pickWarm(["a"], ["a"], 5), []);
// にせのDBとにせの通信
const mkDB = () => { const rows = {}; return { rows, prepare: sql => ({ run: async () => ({}), bind: (...a) => ({ first: async () => rows[a[0]] ? { body: rows[a[0]] } : null, run: async () => { rows[a[0]] = a[4]; return {}; } }) }) }; };
const page = "x".repeat(30000) + [1, 2, 3, 4].map(n => `<td class="Waku">${n}</td>`).join(""), list = Array.from({ length: 8 }, (_, i) => `race_id=20260505040${i + 1}`).join(" ") + " ".repeat(300);
let calls = [], fail = new Set();
const dec = u => atob(decodeURIComponent(String(u).split("u=")[1].split("&")[0]).replace(/-/g, "+").replace(/_/g, "/"));
globalThis.fetch = async u => { const t = dec(u); calls.push(t);
  if (t.includes("race_list_sub")) return fail.has("list") ? { ok: false, headers: { get: () => null }, text: async () => "" } : { ok: true, headers: { get: () => "miss" }, text: async () => list };
  const rid = t.slice(-12); return fail.has(rid) ? { ok: false, headers: { get: () => null }, text: async () => "" } : { ok: true, headers: { get: () => "relay" }, text: async () => page }; };
const nosleep = async () => {};
let env = { DB: mkDB() };
eq("取る回でなければ何もしない", [await runWarm(env, J(12, 0), { sleep: nosleep }), calls.length], [null, 0]);
fail.add("list");
let r = await runWarm(env, J(5, 0), { sleep: nosleep });
eq("一覧が取れない時は次の回に任せる（開催なしと決めつけない）", [r.list, r.none, calls.length], [false, false, 1]);
fail.delete("list"); fail.add("202605050402"); calls = [];
r = await runWarm(env, J(5, 10), { sleep: nosleep });
eq("一覧＋6レースぶん取りに行く", [calls.length, r.races, r.tried], [7, 8, 6]);
eq("取れたぶんだけ済みにする", r.got, r.done);
calls = []; fail.clear();
r = await runWarm(env, J(5, 20), { sleep: nosleep });
r = await runWarm(env, J(5, 30), { sleep: nosleep });
eq("何回かで全部そろう", r.done, 8);
calls = [];
r = await runWarm(env, J(5, 40), { sleep: nosleep });
eq("そろったあとは取りに行かない", [calls.length, r.tried], [0, 0]);
eq("同じレースを二重に数えない", new Set(JSON.parse(env.DB.rows["wm:20261114"]).done).size, 8);
// レースの無い一覧が返る日
const W = (h, m) => Date.UTC(2026, 10, 17, h - 9, m);   // 火曜
env = { DB: mkDB() }; calls = [];
globalThis.fetch = async u => { calls.push(1); return { ok: true, headers: { get: () => "miss" }, text: async () => "<!-- block=race_list_sub (cp) --><div>" + " ".repeat(400) + "</div>" }; };
for (const mm of [0, 10, 20, 30, 40]) r = await runWarm(env, W(5, mm), { sleep: nosleep });
eq("平日は3回見て無ければやめる", [calls.length, r.none], [3, true]);
env = { DB: mkDB() }; calls = [];
for (const mm of [0, 10, 20, 30, 40]) r = await runWarm(env, J(5, mm), { sleep: nosleep });
eq("土日（と月曜）は開催なしと決めつけず見に行き続ける", [calls.length, r.none], [5, false]);

// ---- 前日のうちに翌日分・夜の前に結果（2026-12-22）----
const hd = v => ({ get: () => v });
const F = (h, m) => Date.UTC(2026, 11, 25, h - 9, m);   // 金曜 → 翌日は土曜
eq("前日の取り置きは 12:00〜21:50", [prevSlot(F(11, 50)), prevSlot(F(12, 0)), prevSlot(F(21, 50)), prevSlot(F(22, 0))], [false, true, true, false]);
eq("結果集めは 17:00〜22:20 と 23:20・23:30（22:30・22:50・23:10・23:40 の回は邪魔しない）", [[16, 50], [17, 0], [22, 20], [22, 30], [23, 10], [23, 20], [23, 40]].map(x => resultSlot(F(...x))), [false, true, true, false, false, true, false]);
eq("馬番の入っていないページは馬柱と数えない", [isCard({ ok: true, text: "x".repeat(30000) }), isCard({ ok: true, text: page })], [false, true]);
const L = (date, n) => Array.from({ length: n }, (_, i) => `race_id=2026060507${String(i + 1).padStart(2, "0")}`).join(" ") + " ".repeat(300);
env = { DB: mkDB() }; calls = []; let noNum = true, urls = [];
globalThis.fetch = async u => { const t = dec(u); urls.push(String(u)); calls.push(t); if (t.includes("race_list_sub")) return { ok: true, headers: hd("miss"), text: async () => L("", 12) }; return { ok: true, headers: hd("miss"), text: async () => noNum ? "x".repeat(30000) : page }; };
r = await runWarmNext(env, F(12, 0), { sleep: nosleep });
eq("翌日の一覧を見て、枠順前は済みにしない", [calls[0].includes("kaisai_date=20261226"), r.races, r.done], [true, 12, 0]);
noNum = false; r = await runWarmNext(env, F(12, 10), { sleep: nosleep });
eq("枠順が出たら1回で12レース", [r.done, JSON.parse(env.DB.rows["wp:20261226"]).how.miss], [12, 24]);
calls = []; r = await runWarmNext(env, F(12, 20), { sleep: nosleep }); eq("そろったら取りに行かない", calls.length, 0);
// 当日の朝: 一覧が取れない → 前日の一覧を使う。控えが返っただけなら「新しくできた」に数えない
urls = []; globalThis.fetch = async u => { const t = dec(u); urls.push(String(u)); return t.includes("race_list_sub") ? { ok: false, headers: hd(null), text: async () => "" } : { ok: true, headers: hd("stale-fallback"), text: async () => page }; };
r = await runWarm(env, Date.UTC(2026, 11, 26, 5 - 9, 0), { sleep: nosleep });
eq("朝: 前日の一覧で続ける・控えは数えない・新しくするよう頼む", [r.races, r.got, urls.slice(1).every(u => /refresh=1/.test(u))], [12, 0, true]);
// 平日で開催が無い日は3回でやめる
env = { DB: mkDB() }; calls = []; globalThis.fetch = async () => { calls.push(1); return { ok: false, headers: hd(null), text: async () => "" }; };
for (const mm of [0, 10, 20, 30]) r = await runWarmNext(env, Date.UTC(2026, 11, 22, 12 - 9, mm), { sleep: nosleep });
eq("取れないだけなら、平日でも『開催なし』と決めない", [calls.length, r.none], [4, false]);
calls = []; globalThis.fetch = async () => { calls.push(1); return { ok: true, headers: hd("miss"), text: async () => "<!-- block=race_list_sub (cp) -->" + " ".repeat(400) }; };
for (const mm of [0, 10, 20, 30]) r = await runWarmNext(env, Date.UTC(2026, 11, 22, 12 - 9, mm), { sleep: nosleep });
eq("翌日が平日なら3回見て無ければやめる", [calls.length, r.none], [3, true]);
// 結果集め: 印を付けたレースのうち、まだ保存の無いものだけ
{ const rows = {}, preds = [{ k: "20261226_jra_06", body: JSON.stringify({ tc: "06", races: [1, 2, 3, 4].map(n => ({ race_id: "20260605070" + n, marks: n === 4 ? [] : [{ mk: "◎" }], skip: n === 4 })) }) }];
  const DB = { rows, prepare: sql => ({ run: async () => ({}), bind: (...a) => ({ first: async () => rows[a[0]] ? { body: rows[a[0]] } : null, run: async () => { rows[a[0]] = a[4]; return {}; }, all: async () => ({ results: /FROM predictions/.test(sql) ? preds : /FROM results/.test(sql) ? a.filter(x => x === "202606050701").map(k => ({ k })) : [] }) }) }) };
  const paid = '<tr class="Tansho"><td class="Result"></td><td class="Payout"><span>490円</span></td></tr>'; calls = [];
  globalThis.fetch = async u => { const t = dec(u); calls.push(t.slice(-12)); return { ok: true, headers: hd("relay"), text: async () => t.endsWith("02") ? paid : "まだ" }; };
  r = await runWarmResults({ DB }, Date.UTC(2026, 11, 26, 17 - 9, 0), { sleep: nosleep });
  eq("結果: 保存済みと見送りは除く・払戻のあるものだけ済み", [calls.sort(), r.got], [["202606050702", "202606050703"], 1]);
  calls = []; await runWarmResults({ DB }, Date.UTC(2026, 11, 26, 17 - 9, 10), { sleep: nosleep }); eq("次の回は残りだけ", calls, ["202606050703"]); }
console.log("OK", ok, "NG", ng); process.exit(ng ? 1 : 0);
