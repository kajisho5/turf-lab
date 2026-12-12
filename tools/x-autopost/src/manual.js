/* =====================================================================
   結果を手で入れる（Muse などが netkeiba を見て拾った着順・払戻を、URL を開くだけで入れる。2026-12-13）
   中央の結果ページは、うちのサーバーから取れない日がある。取れなかったレースだけ、外から入れられるようにする。
   入れた結果は、ふだん自動で取った結果と同じ所（results 表）に同じ形で入る。夜の答え合わせのページは、
   結果ページが取れない時にそれを使う（deploy/tweet.html の checkRace）。
   - 入れるだけで投稿はしない。投稿は /stage の gen・post（または all）で。
   - 自動で取れた結果がすでにあるレースは上書きしない（force=1 の時だけ上書き）。
   ===================================================================== */
const SITE = "https://seventh-well.com/odds";
const KINDS = { tan: ["tansho", 1], fuku: ["fukusho", 1], umaren: ["umaren", 2], wide: ["wide", 2], umatan: ["umatan", 2], fuku3: ["fuku3", 3], tan3: ["tan3", 3] };

/** "5:490" や "3-5:1,230,5-12:800"（組はカンマ区切り）を [{nums:["3","5"],yen:1230}] に。読めなければ例外 */
export function parsePays(s, per) {
  const out = [];
  const items = String(s || "").replace(/[，、]/g, ",").replace(/[円\s]/g, "").replace(/(\d),(\d{3})(?=,|$|[^0-9])/g, "$1$2").split(",").filter(Boolean);
  for (const it of items) {
    const m = it.match(/^(\d{1,2}(?:[-ー－→>]\d{1,2})*):(\d+)$/);
    if (!m) throw new Error(`払戻の書き方が読めない: ${it}（例 5:490 や 3-5:1230）`);
    const nums = m[1].split(/[-ー－→>]/).map(n => String(+n));
    if (nums.length !== per) throw new Error(`組の馬番の数が合わない: ${it}（${per}頭ぶん必要）`);
    if (nums.some(n => +n < 1 || +n > 18)) throw new Error(`馬番は1〜18: ${it}`);
    out.push({ nums, yen: +m[2] });
  }
  return out;
}
/** 着順 "5-3-12-1-..."（1着から順の馬番）を {馬番:着順} に */
export function parseOrder(s) {
  const nums = String(s || "").split(/[-ー－,、\s>→]+/).filter(Boolean).map(n => +n);
  if (nums.length < 3) throw new Error("着順は少なくとも3着まで（例 order=5-3-12）");
  if (nums.some(n => !(n >= 1 && n <= 18))) throw new Error("着順の馬番は1〜18");
  if (new Set(nums).size !== nums.length) throw new Error("着順に同じ馬番が2回ある");
  const ranks = {};
  nums.forEach((n, i) => { ranks[String(n)] = i + 1; });
  return ranks;
}
/** URL の値から、保存する結果を作る。足りなければ例外 */
export function buildResult(q) {
  const rid = String(q.rid || "");
  if (!/^\d{12}$/.test(rid)) throw new Error("rid は12桁のレース番号（netkeiba の race_id）");
  const ranks = parseOrder(q.order);
  const pays = {};
  for (const [k, [name, per]] of Object.entries(KINDS)) pays[name] = q[k] ? parsePays(q[k], per) : [];
  if (!pays.tansho.length || !pays.fukusho.length) throw new Error("単勝（tan）と複勝（fuku）は必須");
  const win = Object.keys(ranks).find(n => ranks[n] === 1);
  if (!pays.tansho.some(p => p.nums[0] === win)) throw new Error(`単勝の馬番（${pays.tansho.map(p => p.nums[0]).join(",")}）が1着（${win}）と合わない`);
  const finishers = Object.keys(ranks).map(n => ({ num: n, rank: ranks[n], name: null, jockey: null, pop: null, waku: null }));
  return { race_id: rid, ranks, finishers, pays, src: "manual" };
}
async function getJson(u) { try { const r = await fetch(u); return r.ok ? await r.json() : null; } catch { return null; } }

/** 入れる。force でなければ、すでにある結果は上書きしない */
export async function saveManual(q, { fetchFn } = {}) {
  const f = fetchFn || fetch;
  const it = buildResult(q);
  if (q.force !== "1") {
    const have = await f(`${SITE}/results.php?action=get&ids=${it.race_id}&_=${Date.now()}`).then(r => r.ok ? r.json() : null).catch(() => null);
    if (have && have.results && !Array.isArray(have.results) && have.results[it.race_id]) {
      return { ok: false, refused: true, reason: "このレースの結果はもう入っています（上書きは force=1）", rid: it.race_id };
    }
  }
  const r = await f(`${SITE}/results.php?action=save`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(it) });
  const j = r.ok ? await r.json().catch(() => null) : null;
  if (!j || !j.ok || !j.saved) return { ok: false, error: `保存できなかった（${r.status}）`, rid: it.race_id };
  return { ok: true, saved: it };
}
/** その日・そのモードで、印を付けたのに結果がまだ無いレースと、入れる URL のひな形 */
export async function missingList(base, key, date, mode) {
  const s = await getJson(`${SITE}/predictions.php?action=summary&date=${date}&mode=${mode}&_=${Date.now()}`);
  if (!s || !s.ok) return { ok: false, error: "予想の件数を読めない" };
  const host = mode === "nar" ? "https://nar.netkeiba.com" : "https://race.netkeiba.com";
  const missing = [];
  (s.tracks || []).forEach(t => (t.noResult || []).forEach(rid => missing.push({
    rid, track: t.trackName, no: +rid.slice(-2),
    netkeiba: `${host}/race/result.html?race_id=${rid}`,
    input: `${base}/result?key=${key ? "<KEY>" : ""}&rid=${rid}&order=1着-2着-3着-…&tan=馬番:円&fuku=馬番:円,馬番:円,馬番:円&umaren=a-b:円&wide=a-b:円,a-c:円,b-c:円&umatan=a-b:円&fuku3=a-b-c:円&tan3=a-b-c:円`,
  })));
  return { ok: true, date, mode, total: s.total, missing };
}
