/* =====================================================================
   出馬表（馬柱5走）を手で入れる（Muse などが netkeiba を見て写したもの。2026-12-13）
   うちのサーバーが netkeiba の出馬表を取れない日の代わり。入れた中身から netkeiba の馬柱ページと同じ形の HTML を作り、
   manual_page 表に置く。予想ページは中継（proxy.php）を通して出馬表を読むので、そこが自分で取れない時にこれを返す
   （cloudflare/src/api/proxy.ts）。採点の計算は、ふだん自動で取った時とまったく同じものが動く。
   - 馬・騎手・調教師の netkeiba の番号（リンクの中の番号）を入れると、ふだんと同じ索引が引ける。無いと少し弱くなる。
   - 入れるだけで投稿はしない。作り直しと投稿は /stage で。
   ===================================================================== */
const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const HOST = { jra: "https://race.netkeiba.com", nar: "https://nar.netkeiba.com" };
export const cardURL = (mode, rid) => `${HOST[mode]}/race/shutuba_past.html?race_id=${rid}`;
export async function sha1hex(s) {
  const b = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(s));
  return [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
}
const gradeIcon = (name) => {
  const n = String(name || "").normalize("NFKC").replace(/\s/g, "");
  if (/\((GI|G1|JpnI|Jpn1)\)/i.test(n)) return 1;
  if (/\((GII|G2|JpnII|Jpn2)\)/i.test(n)) return 2;
  if (/\((GIII|G3|JpnIII|Jpn3)\)/i.test(n)) return 3;
  return 0;
};

/** 1走ぶん "YYYYMMDD,過去レースの番号,着順,レース名,芝1600,良,1:25.9,頭数,馬番,人気,騎手,斤量,通過順,上り,体重(増減)" */
export function parseRun(s) {
  const f = String(s).split(",").map(x => x.trim());
  if (f.length < 15) throw new Error(`近走の項目が足りない（15個必要・${f.length}個）: ${s}`);
  const [date, rid, rank, name, course, going, time, field, num, pop, jockey, kin, pass, last3f, bw] = f;
  if (!/^\d{8}$/.test(date)) throw new Error(`近走の日付は YYYYMMDD: ${date}`);
  if (rid && !/^\d{12}$/.test(rid)) throw new Error(`近走のレース番号は12桁（分からなければ空）: ${rid}`);
  if (!/^(芝|ダ|障)\d{3,4}$/.test(course.replace(/外|内|直/g, ""))) throw new Error(`コースは 芝1600 や ダ1400: ${course}`);
  if (!/^(良|稍重|重|不良)$/.test(going)) throw new Error(`馬場は 良・稍重・重・不良: ${going}`);
  return { date, rid, rank, name, course: course.replace(/外|内|直/g, ""), going, time, field, num, pop, jockey, kin, pass, last3f, bw };
}
/** 1頭ぶん "枠|馬名|馬の番号|性齢|斤量|騎手|騎手の番号|所属・厩舎|調教師の番号|父|母父|B" */
export function parseHorse(s) {
  const f = String(s).split("|").map(x => x.trim());
  if (f.length < 9) throw new Error(`馬の項目が足りない（少なくとも9個）: ${s}`);
  const [waku, name, hid, sexAge, kin, jockey, jid, trainer, tid, sire = "", damsire = "", blinker = ""] = f;
  if (!/^[1-8]$/.test(waku)) throw new Error(`枠は1〜8: ${waku}`);
  if (!name) throw new Error("馬名が空");
  if (hid && !/^[A-Za-z0-9]{6,12}$/.test(hid)) throw new Error(`馬の番号が変: ${hid}`);
  if (!/^[牡牝セ]\d{1,2}$/.test(sexAge)) throw new Error(`性齢は 牡3 のように: ${sexAge}`);
  if (!/^\d{2}(\.\d)?$/.test(kin)) throw new Error(`斤量は 57.0 のように: ${kin}`);
  return { waku, name, hid, sexAge, kin: (+kin).toFixed(1), jockey, jid, trainer, tid, sire, damsire, blinker: /^(B|1|有)$/i.test(blinker) };
}

function pastCell(p) {
  const rk = /^\d{1,2}$/.test(p.rank) ? p.rank : "";
  const cls = rk && +rk <= 3 ? ` Ranking_${rk}` : "";
  const y = p.date.slice(0, 4), m = +p.date.slice(4, 6), d = +p.date.slice(6, 8);
  const g = gradeIcon(p.name);
  const link = p.rid ? `<a href="https://race.netkeiba.com/race/${p.rid}/">${esc(p.name)}</a>` : `<span>${esc(p.name)}</span>`;
  return `<td class="Past${cls}"><div class="Data01"><span>${y}.${m}.${d}</span> <span>${rk ? rk : esc(p.rank)}</span></div>`
    + `<div class="Data02">${link}${g ? `<span class="Icon_GradeType Icon_GradeType${g}"></span>` : ""}</div>`
    + `<div class="Data05">${esc(p.course)} ${esc(p.time)} ${esc(p.going)}</div>`
    + `<div class="Data03">${esc(p.field)}頭 ${esc(p.num)}番 ${esc(p.pop)}人 ${esc(p.jockey)} ${esc(p.kin)}</div>`
    + `<div class="Data06">${esc(p.pass)} (${esc(p.last3f)}) ${esc(p.bw)}</div></td>`;
}
/** 入れた中身から、netkeiba の馬柱ページと同じ形の HTML を作る */
export function buildCardHTML(q) {
  const rid = String(q.rid || "");
  if (!/^\d{12}$/.test(rid)) throw new Error("rid は12桁のレース番号");
  const course = String(q.course || "");
  if (!/^(芝|ダ)\d{3,4}$/.test(course)) throw new Error("course は 芝1600 や ダ1400");
  const going = String(q.going || "良");
  if (!/^(良|稍重|重|不良)$/.test(going)) throw new Error("going は 良・稍重・重・不良");
  const post = String(q.post || "");
  const nums = Object.keys(q).filter(k => /^h\d{1,2}$/.test(k) && q[k]).map(k => +k.slice(1)).sort((a, b) => a - b);
  if (nums.length < 2) throw new Error("馬が2頭以上必要（h1, h2, …）");
  const rows = nums.map(n => {
    const h = parseHorse(q["h" + n]);
    const runs = String(q["p" + n] || "").split(";").map(x => x.trim()).filter(Boolean).slice(0, 5).map(parseRun);
    const hLink = `<a href="https://db.netkeiba.com/horse/${esc(h.hid || "x00000")}/" title="${esc(h.name)}">${esc(h.name)}</a>`;
    const jLink = `<a href="https://db.netkeiba.com/jockey/result/recent/${esc(h.jid || "x0000")}/">${esc(h.jockey)}</a>`;
    const tLink = h.tid ? `<a href="https://db.netkeiba.com/trainer/result/recent/${esc(h.tid)}/">${esc(h.trainer)}</a>` : esc(h.trainer);
    return `<tr class="HorseList"><td class="Waku${h.waku}">${h.waku}</td><td class="Waku">${n}</td>`
      + `<td class="Horse_Info"><div class="Horse01">${esc(h.sire)}</div><div class="Horse02">${hLink}${h.blinker ? `<span class="Mark">B</span>` : ""}</div>`
      + (h.damsire ? `<div class="Horse04">(${esc(h.damsire)})</div>` : "") + `<div class="Horse05">${tLink}</div></td>`
      + `<td class="Barei">${esc(h.sexAge)}</td><td class="Jockey">${jLink}<span>${h.kin}</span></td><td class="Weight"></td>`
      + runs.map(pastCell).join("") + `</tr>`;
  });
  return `<!DOCTYPE html><html><head><meta charset="UTF-8"><title>${esc(q.name || "")} 馬柱 | 手入力</title></head><body>`
    + `<!-- 手で入れた出馬表（${esc(q.src || "manual")}）race_id=${rid} -->`
    + `<h1 class="RaceName">${esc(q.name || "")}</h1>`
    + `<div class="RaceData01">${esc(post)}${post ? "発走 / " : ""}${course}m / 馬場:${going}</div>`
    + `<a href="${cardURL(String(q.mode || "jra"), rid)}"></a>`
    + `<table class="Shutuba_Past5_Table">${rows.join("")}</table></body></html>`;
}
/** 入れる（manual_page 表へ）。force でなければ、すでにあるものは上書きしない */
export async function saveCard(env, q) {
  const mode = q.mode === "nar" ? "nar" : "jra";
  const html = buildCardHTML({ ...q, mode });
  const url = cardURL(mode, q.rid), k = await sha1hex(url);
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS manual_page (k TEXT PRIMARY KEY, url TEXT NOT NULL, ctype TEXT NOT NULL, body TEXT NOT NULL, src TEXT, at INTEGER NOT NULL)").run();
  if (q.force !== "1") {
    const have = await env.DB.prepare("SELECT 1 FROM manual_page WHERE k=?").bind(k).first();
    if (have) return { ok: false, refused: true, reason: "このレースの出馬表はもう入っています（上書きは force=1）", rid: q.rid };
  }
  await env.DB.prepare("INSERT OR REPLACE INTO manual_page(k,url,ctype,body,src,at) VALUES(?,?,?,?,?,?)")
    .bind(k, url, "text/html; charset=UTF-8", html, String(q.src || "manual").slice(0, 40), Date.now()).run();
  const horses = Object.keys(q).filter(x => /^h\d{1,2}$/.test(x)).length;
  return { ok: true, rid: q.rid, mode, horses, bytes: html.length, note: "入りました。予想を作り直すには /stage の step=fetch に force=1（朝）" };
}
