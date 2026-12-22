/* proxy.php / proxy_seed.php の置き換え（netkeiba取得の自前プロキシ）
 *  ① キャッシュが90秒以内ならそれを返す（連打の負荷軽減）
 *  ② 直接取得（200〜399 かつ 200バイト超で成功）
 *  ③ r.jina.ai 中継（html → 小さければ markdown）。劣化上書きガードつき
 *  ④ 6時間以内の古いキャッシュ（結果ページは対象外）
 */
import { Ctx, Env, resp, json, q, sha1, nowSec, readJson, toAB } from '../lib';

const TTL_FRESH = 90;
const TTL_STALE = 21600;
const TTL_CARD = 30 * 3600;     // 馬柱の控えを使ってよい長さ（前日の昼に取った分を、翌日の朝に使うため）
const TTL_CARD_REFRESH = 2 * 3600;   // refresh=1（控えを新しくする回）の時に、控えで済ませてよい長さ
const TTL_FINAL = 14 * 86400;   // 払戻まで入った結果のページ（もう変わらない）を取っておく長さ

/* 結果のページで、単勝の払戻の行まで入っているか（＝確定済み。あとから変わらない）。
   ★2026-11-14★ 中央（race.netkeiba.com）は直接取りに行くと 400 が返ることが多く、中継も続けて頼むと断られる（429）。
   夜の答え合わせは全レースの結果を一度に取りに行くので、ほとんど取れずに「確定レースなし」になり、中央の夜の投稿が出なかった。
   一度でも取れた確定済みの結果は取っておいて、次からはそれを返す（取り直さない）。 */
function isFinalResult(url: string, body: Uint8Array): boolean {
  if (!/\/race\/result\.html/.test(url) || body.length < 5000) return false;
  const t = new TextDecoder().decode(body);
  return /<tr class="Tansho">[\s\S]{0,2000}?class="Payout">\s*<span>\s*[\d,]+/.test(t);
}
const WL = /^https:\/\/[a-z0-9.-]*\.(netkeiba|keeeeeeba)\.com\//i;
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36';

interface Cached { code: number; ctype: string; body: Uint8Array; age: number }

export async function cacheRead(env: Env, url: string): Promise<Cached | null> {
  const r = await env.DB.prepare('SELECT code, ctype, body, at FROM proxy_cache WHERE k=?').bind(await sha1(url)).first<{ code: number; ctype: string; body: ArrayBuffer; at: number }>();
  if (!r || !r.body) return null;
  const body = new Uint8Array(r.body as ArrayBuffer);
  if (body.length === 0) return null;
  return { code: r.code, ctype: r.ctype, body, age: nowSec() - r.at };
}
export async function cacheWrite(env: Env, url: string, code: number, ctype: string, body: Uint8Array): Promise<void> {
  if (body.length > 1_900_000) return;       // D1の1行上限。netkeibaのページは数十KBなので通常は来ない
  try {
    await env.DB.prepare('INSERT OR REPLACE INTO proxy_cache(k,code,ctype,body,at) VALUES(?,?,?,?,?)')
      .bind(await sha1(url), code, ctype, toAB(body), nowSec()).run();
  } catch (e) { console.error('proxy cache write', e); }
}

function b64urlDecode(u: string): string | null {
  let b = u.replace(/-/g, '+').replace(/_/g, '/');
  const pad = b.length % 4;
  if (pad) b += '='.repeat(4 - pad);
  if (!/^[A-Za-z0-9+/]*={0,2}$/.test(b)) return null;
  try {
    const bin = atob(b);
    // base64_decode は生バイト。URLとして使うので UTF-8 として読む
    return new TextDecoder().decode(Uint8Array.from(bin, (ch) => ch.charCodeAt(0)));
  } catch { return null; }
}

/** 直接取得。netkeibaの1回分 */
export async function directFetch(url: string, timeoutMs = 20000): Promise<{ ok: boolean; code: number; ctype: string; body: Uint8Array | null }> {
  try {
    const r = await fetch(url, {
      headers: { 'User-Agent': UA, Accept: 'text/html,application/xhtml+xml,*/*', 'Accept-Language': 'ja,en;q=0.8', Referer: 'https://nar.netkeiba.com/' },
      redirect: 'follow', signal: AbortSignal.timeout(timeoutMs),
    });
    const body = new Uint8Array(await r.arrayBuffer());
    const code = r.status;
    const ctype = r.headers.get('content-type') ?? '';
    return { ok: code >= 200 && code < 400 && body.length > 200, code, ctype, body };
  } catch {
    return { ok: false, code: 0, ctype: '', body: null };
  }
}

/* ★2026-12-13★ 中継（r.jina.ai）が「混んでいるので○秒待って」（429）を返したら、その秒数だけ待って取り直す。
   中央（race.netkeiba.com）は直接だと 400 なので中継しか道が無い。夜の答え合わせは30レース前後を続けて頼むため、
   429 で即あきらめていた結果、12/5・12/6・12/12 の中央の夜は結果が半分ほどしか取れず、投稿が止まった。
   待つのは1回あたり最大8秒、合わせて最大25秒まで（ページ側の待ち時間に収める）。 */
const JINA_WAIT_TOTAL_MS = 25000;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
export function retryAfterMs(body: string | null): number {
  let sec = 2;
  try { const j = JSON.parse(body ?? '') as { retryAfter?: unknown }; if (typeof j.retryAfter === 'number' && j.retryAfter > 0) sec = j.retryAfter; } catch { /* 本文が JSON でなければ既定の2秒 */ }
  return Math.min(8, sec) * 1000 + Math.floor(Math.random() * 700);
}
async function jinaOnce(url: string, htmlMode: boolean, key?: string, timeoutMs = 30000): Promise<{ b: string | null; c: number }> {
  const h: Record<string, string> = { Accept: 'text/html,application/json,*/*', 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36' };
  if (htmlMode) h['X-Return-Format'] = 'html';
  if (key) h.Authorization = 'Bearer ' + key;   // 鍵があれば1分500件まで（無いと20件。Cloudflare の出口は他の人と共有なので、すぐ使い切られる）
  try {
    const r = await fetch('https://r.jina.ai/' + url, { headers: h, signal: AbortSignal.timeout(timeoutMs) });
    return { b: await r.text(), c: r.status };
  } catch { return { b: null, c: 0 }; }
}
/* 鍵が使えない（残高切れ・無効）と分かったら、10分は鍵を付けずに頼む（毎回断られてから頼み直すと倍の時間がかかる） */
let keyDeadUntil = 0;
async function jina(url: string, htmlMode: boolean, key0?: string): Promise<{ b: string | null; c: number }> {
  const t0 = Date.now();
  let key = Date.now() < keyDeadUntil ? undefined : key0;
  let r = await jinaOnce(url, htmlMode, key);
  /* 鍵の残高切れ（402）・鍵が無効（401）なら、鍵なしで頼み直す（12/13 朝、鍵の無料分を使い切って中央の出馬表が取れなくなった） */
  if (key && (r.c === 402 || r.c === 401)) { console.error('jina key', r.c); keyDeadUntil = Date.now() + 600_000; key = undefined; r = await jinaOnce(url, htmlMode); }
  while (r.c === 429) {
    const w = retryAfterMs(r.b);
    if (Date.now() - t0 + w > JINA_WAIT_TOTAL_MS) break;
    await sleep(w);
    r = await jinaOnce(url, htmlMode, key);
  }
  return r;
}

/** proxy.php 本体。他のモジュール（race.php相当など）からも使えるよう、結果だけ返す版 */
/* 馬番まで入った馬柱ページか（枠順が決まる前のページや、中身の無いページを控えとして使わない） */
export function isFullCard(body: Uint8Array): boolean {
  return body.length > 5000 && (new TextDecoder().decode(body).match(/class="Waku"[^>]*>\s*\d/g) ?? []).length >= 3;
}

export async function proxyGet(env: Env, url: string, diag = false, refresh = false): Promise<Response> {
  const base = { 'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store' };
  const volatile = /\/race\/result\.html/.test(url);
  const cached = await cacheRead(env, url);

  if (cached && cached.code >= 200 && cached.code < 400 && cached.age < TTL_FINAL && isFinalResult(url, cached.body)) {
    const h: Record<string, string> = { ...base, 'X-Proxy-Cache': 'final' };
    if (cached.ctype) h['Content-Type'] = cached.ctype;
    return resp(cached.body, cached.code, h);
  }
  if (cached && cached.age < TTL_FRESH && cached.code >= 200 && cached.code < 400) {
    const h: Record<string, string> = { ...base, 'X-Proxy-Cache': 'fresh' };
    if (cached.ctype) h['Content-Type'] = cached.ctype;
    return resp(cached.body, cached.code, h);
  }

  /* ★手で入れたページ（2026-12-13）★ Muse などが netkeiba を見て写した出馬表（自動投稿の /card で入る）。
     自分で取れない日の代わり。入っていれば取りに行かずにそれを返す（中継は遅く、残高切れの日もある） */
  try {
    const man = await env.DB.prepare('SELECT ctype, body FROM manual_page WHERE k=?').bind(await sha1(url)).first<{ ctype: string; body: string }>();
    if (man && man.body) return resp(new TextEncoder().encode(man.body), 200, { ...base, 'X-Proxy-Cache': 'manual', 'Content-Type': man.ctype || 'text/html; charset=UTF-8' });
  } catch { /* 表がまだ無ければ使わない */ }

  const d = await directFetch(url);
  const h0: Record<string, string> = { ...base };
  if (d.ctype) h0['Content-Type'] = d.ctype;
  if (d.ok && d.body) {
    await cacheWrite(env, url, d.code, d.ctype, d.body);
    return resp(d.body, d.code, { ...h0, 'X-Proxy-Cache': 'miss' });
  }

  /* ★馬柱ページは控えがあれば中継に行かない（2026-12-13、12/22 に30時間まで延長）★
     直接取れない時だけここに来る。中継は遅く（1件数十秒）、残高切れの日もある。前日の昼から取っておいた控え（自動投稿の src/warm.js）を使う。
     朝の5:00〜8:20 は refresh=1 で頼まれ、2時間より古い控えは中継で新しくしに行く（取消などを拾うため）。取れなければ下の③で控えを返す */
  const isCard = /shutuba_past\.html/.test(url), isList = /\/top\/race_list_sub\.html\?.*kaisai_date=/.test(url);
  const full = !!cached && ((isCard && isFullCard(cached.body)) || (isList && /race_id=\d{12}/.test(new TextDecoder().decode(cached.body))));   // 開催一覧も同じ扱い
  if (full && cached && cached.age < (refresh ? TTL_CARD_REFRESH : TTL_CARD) && cached.code >= 200 && cached.code < 400) {
    const h: Record<string, string> = { ...h0, 'X-Proxy-Cache': 'stale-quick' };
    if (cached.ctype) h['Content-Type'] = cached.ctype;
    return resp(cached.body, 200, h);
  }

  // ② 中継（r.jina.ai）
  /* ★オッズは1回だけ・6秒まで（2026-12-22）★ 12/13 に「断られたら待って取り直す」を入れてから、オッズ1件に50秒前後かかるようになり、
     中央36レースの朝の回が7分の制限で必ず落ちていた。オッズが無くても印（◎○▲△）は変わらない（12/20 の中央36レースで実測。信頼度の数字は6レースで下がった）ので、待たない */
  const isOdds = /\/api\/api_get_\w+_odds\.html|odds_get_form/.test(url);
  let { b: jbody, c: jcode } = isOdds ? await jinaOnce(url, true, Date.now() < keyDeadUntil ? undefined : env.JINA_API_KEY, 6000) : await jina(url, true, env.JINA_API_KEY);
  if (!isOdds && !(jbody !== null && jcode === 200 && jbody.length > 1000)) {
    const j2 = await jina(url, false, env.JINA_API_KEY);
    if (j2.b !== null && j2.c === 200 && j2.b.length > (jbody ?? '').length) { jbody = j2.b; jcode = j2.c; }
  }
  if (diag) {
    return resp(JSON.stringify({
      direct_code: d.code, direct_len: d.body ? d.body.length : -1, jina_key: !!env.JINA_API_KEY, jina_code: jcode, jina_len: jbody !== null ? jbody.length : -1,
      jina_err: jbody === null ? 'curl_false' : jbody.slice(0, 120),
    }), 200, { ...h0, 'Content-Type': 'application/json' });
  }
  if (jbody !== null && jcode === 200 && jbody.length > 200) {
    let m = jbody.match(/^<html><head><\/head><body>([\s\S]*)<\/body><\/html>\s*$/);
    if (m) jbody = m[1];
    m = jbody.match(/^Title:[\s\S]*?Markdown Content:\s*\n([\s\S]*)$/);
    if (m) { const inner = m[1].trim(); if (inner !== '' && (inner[0] === '{' || inner[0] === '[')) jbody = inner; }
    const lt = jbody.replace(/^\s+/, '');
    const jct = lt !== '' && (lt[0] === '{' || lt[0] === '[') ? 'application/json; charset=UTF-8' : 'text/html; charset=UTF-8';
    const bytes = new TextEncoder().encode(jbody);
    // ★劣化上書きガード★ 既存より大幅に小さい中継結果で良いキャッシュを潰さない
    const worse = !!cached && bytes.length < cached.body.length * 0.6;
    if (!worse) await cacheWrite(env, url, 200, jct, bytes);
    else if (!volatile && cached!.age < TTL_STALE) {
      const h: Record<string, string> = { ...h0, 'X-Proxy-Cache': 'stale-kept' };
      if (cached!.ctype) h['Content-Type'] = cached!.ctype;
      return resp(cached!.body, 200, h);
    }
    return resp(bytes, 200, { ...h0, 'X-Proxy-Cache': 'relay', 'Content-Type': jct });
  }

  // ③ 古くてもキャッシュ（結果ページは除く）
  if (!volatile && cached && cached.age < (full ? TTL_CARD : TTL_STALE) && cached.code >= 200 && cached.code < 400) {
    const h: Record<string, string> = { ...h0, 'X-Proxy-Cache': 'stale-fallback' };
    if (cached.ctype) h['Content-Type'] = cached.ctype;
    return resp(cached.body, 200, h);
  }
  if (!d.body || d.code === 0) return resp('fetch failed', 502, h0);
  return resp(d.body, d.code || 200, h0);
}

export async function proxy(c: Ctx): Promise<Response> {
  const { env, url } = c;
  let target = '';
  const u = q(url, 'u');
  if (u !== undefined && u !== '') { const d = b64urlDecode(u); if (d !== null) target = d; }
  else if (q(url, 'url') !== undefined) target = q(url, 'url')!;
  if (target === '' || !WL.test(target)) return resp('bad url', 400, { 'Access-Control-Allow-Origin': '*', 'Content-Type': 'text/html; charset=UTF-8' });
  return proxyGet(env, target, q(url, 'diag') !== undefined, q(url, 'refresh') === '1');
}

export async function proxySeed(c: Ctx): Promise<Response> {
  const { env, req, url } = c;
  const H = { 'Content-Type': 'application/json; charset=UTF-8' };
  if ((q(url, 't') ?? '') !== env.SEED_TOKEN) return json({ ok: false, error: 'forbidden' }, 403, H);
  const r = (await readJson(req)) as Record<string, unknown> | null;
  const target = String(r?.url ?? '');
  const b64 = String(r?.body_b64 ?? '');
  const ctype = String(r?.ctype ?? 'text/html; charset=UTF-8');
  if (target === '' || !WL.test(target)) return json({ ok: false, error: 'bad url' }, 400, H);
  let body: Uint8Array | null = null;
  try { if (/^[A-Za-z0-9+/\s]*={0,2}\s*$/.test(b64)) body = Uint8Array.from(atob(b64.replace(/\s/g, '')), (ch) => ch.charCodeAt(0)); } catch { body = null; }
  if (!body || body.length < 200) return json({ ok: false, error: 'bad body' }, 400, H);
  await cacheWrite(env, target, 200, ctype, body);
  return json({ ok: true, file: (await sha1(target)) + '.cache', bytes: body.length }, 200, H);
}
