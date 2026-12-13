// 出馬表を手で入れる（src/card.js）の試験。データは架空
import { parseRun, parseHorse, buildCardHTML, saveCard, cardURL, sha1hex } from "../src/card.js";
let ok = 0, ng = 0;
const eq = (n, a, b) => { const r = JSON.stringify(a) === JSON.stringify(b); r ? ok++ : (ng++, console.log("NG", n, JSON.stringify(a), JSON.stringify(b))); };
const thr = (n, f, re) => { try { f(); ng++; console.log("NG(例外なし)", n); } catch (e) { re.test(e.message) ? ok++ : (ng++, console.log("NG", n, e.message)); } };
eq("1走", parseRun("20261129,202699050811,8,架空特別,ダ1400,良,1:25.9,14,4,10,架空騎手,57.0,2-2,38.4,528(+2)").course, "ダ1400");
eq("外回りの外は落とす", parseRun("20261115,,4,架空特別,芝1600外,重,1:34.6,18,12,7,架空騎手,56.0,2-2,34.6,458(-4)").course, "芝1600");
thr("項目不足", () => parseRun("20261129,1,8"), /足りない/);
thr("馬場が変", () => parseRun("20261129,,8,架空,ダ1400,やや重,1:25.9,14,4,10,架空,57.0,2-2,38.4,528(+2)"), /馬場/);
eq("1頭", parseHorse("1|オッタースター|2099100001|牡3|57|架空騎手|09999|栗東・架空|09998|架空父||B").kin, "57.0");
thr("性齢が変", () => parseHorse("1|オッタースター|2099100001|3歳|57|架空|1|栗東|1"), /性齢/);
const q = { rid: "202699050407", name: "架空特別", course: "芝1600", going: "良", post: "13:20",
  h1: "1|オッタースター|2099100001|牡3|57.0|架空騎手|09999|栗東・架空|09998|架空父|架空母父|", p1: "20261129,202699050811,8,架空特別,ダ1400,良,1:25.9,14,4,10,架空騎手,57.0,2-2,38.4,528(+2)",
  h2: "2|カワウソラン|2099100002|牝4|56.0|架空騎手二|09997|美浦・架空|09996|架空父||" };
const html = buildCardHTML(q);
eq("馬柱の形", [(html.match(/class="HorseList"/g) || []).length, /RaceData01[^<]*13:20発走 \/ 芝1600m \/ 馬場:良/.test(html), /class="Past Ranking/.test(html) || /class="Past"/.test(html)], [2, true, true]);
thr("馬が1頭", () => buildCardHTML({ ...q, h2: undefined }), /2頭/);
thr("コースが変", () => buildCardHTML({ ...q, course: "1600" }), /course/);
// 保存: 鍵は netkeiba の馬柱ページの URL の SHA-1（proxy が読む形と同じ）
const rows = new Map();
const env = { DB: { prepare: (sql) => ({ run: async () => ({}), bind: (...a) => ({ first: async () => rows.has(a[0]) ? { 1: 1 } : null, run: async () => { rows.set(a[0], { url: a[1], body: a[3] }); return {}; } }) }) } };
const r = await saveCard(env, q);
const k = await sha1hex(cardURL("jra", q.rid));
eq("入れた", [r.ok, r.horses, rows.has(k), rows.get(k).url], [true, 2, true, "https://race.netkeiba.com/race/shutuba_past.html?race_id=202699050407"]);
eq("2回目は断る", (await saveCard(env, q)).refused, true);
eq("force は上書き", (await saveCard(env, { ...q, force: "1" })).ok, true);
console.log("OK", ok, "NG", ng); process.exit(ng ? 1 : 0);
