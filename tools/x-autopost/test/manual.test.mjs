// 結果を手で入れる（src/manual.js）の試験。データは架空
import { parsePays, parseOrder, buildResult, saveManual } from "../src/manual.js";
let ok = 0, ng = 0;
const eq = (n, a, b) => { const r = JSON.stringify(a) === JSON.stringify(b); r ? ok++ : (ng++, console.log("NG", n, JSON.stringify(a), JSON.stringify(b))); };
const thr = (n, f, re) => { try { f(); ng++; console.log("NG(例外なし)", n); } catch (e) { re.test(e.message) ? ok++ : (ng++, console.log("NG", n, e.message)); } };
eq("単勝", parsePays("5:490", 1), [{ nums: ["5"], yen: 490 }]);
eq("複勝3つ", parsePays("5:150,3:220,12:310", 1).map(p => p.nums[0] + ":" + p.yen), ["5:150", "3:220", "12:310"]);
eq("円・空白・全角読点", parsePays("5:150円、 3:220円", 1).length, 2);
eq("3桁区切りのカンマ", parsePays("3-5:1,230", 2), [{ nums: ["3", "5"], yen: 1230 }]);
eq("ワイド3組", parsePays("3-5:450,5-12:800,3-12:1,900", 2).map(p => p.yen), [450, 800, 1900]);
eq("3連単", parsePays("5-3-12:20000", 3), [{ nums: ["5", "3", "12"], yen: 20000 }]);
thr("組の数が違う", () => parsePays("5:490", 2), /数が合わない/);
thr("読めない", () => parsePays("ごばん", 1), /読めない/);
eq("着順", parseOrder("5-3-12-1"), { 5: 1, 3: 2, 12: 3, 1: 4 });
thr("着順2頭", () => parseOrder("5-3"), /3着まで/);
thr("着順の重複", () => parseOrder("5-3-5"), /2回/);
const q = { rid: "202699010101", order: "5-3-12", tan: "5:490", fuku: "5:150,3:220,12:310", umaren: "3-5:1230" };
const r = buildResult(q);
eq("できた結果", [r.race_id, r.ranks, r.pays.tansho, r.pays.umaren[0].yen, r.pays.wide, r.src], ["202699010101", { 5: 1, 3: 2, 12: 3 }, [{ nums: ["5"], yen: 490 }], 1230, [], "manual"]);
thr("単勝が1着と合わない", () => buildResult({ ...q, tan: "3:490" }), /合わない/);
thr("複勝が無い", () => buildResult({ ...q, fuku: "" }), /必須/);
thr("rid が変", () => buildResult({ ...q, rid: "123" }), /12桁/);
// 保存: すでにあれば上書きしない・force なら上書き
const mkFetch = (have) => { const calls = []; const f = async (u, o) => { calls.push([u, o && o.method]); if (/action=get/.test(u)) return { ok: true, json: async () => ({ results: have ? { "202699010101": {} } : [] }) }; return { ok: true, status: 200, json: async () => ({ ok: true, saved: 1 }) }; }; f.calls = calls; return f; };
let f = mkFetch(false); eq("無ければ入れる", [(await saveManual(q, { fetchFn: f })).ok, f.calls.filter(c => c[1] === "POST").length], [true, 1]);
f = mkFetch(true); eq("あれば断る", [(await saveManual(q, { fetchFn: f })).refused, f.calls.filter(c => c[1] === "POST").length], [true, 0]);
f = mkFetch(true); eq("force なら上書き", (await saveManual({ ...q, force: "1" }, { fetchFn: f })).ok, true);
console.log("OK", ok, "NG", ng); process.exit(ng ? 1 : 0);
