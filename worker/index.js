// SMI India - Cloudflare Worker: login gate + always-on live monitor (cron every minute) + /api/live.
// Runs whether or not anyone has the dashboard open. State lives in D1 (binding DB), not KV.
// Secrets (set by CI with `wrangler secret bulk`, never in this repo): AUTH_USER, AUTH_PASS_HASH (sha256 hex), SESSION_KEY.

const COOKIE = 'smi_in_session';
const MAX_AGE = 30 * 24 * 3600;
const enc = new TextEncoder();
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36';
const NOSTORE = { 'Cache-Control': 'no-store, private', 'X-Robots-Tag': 'noindex, nofollow', 'Referrer-Policy': 'no-referrer' };
const SESSION_MIN = 375; // 9:15-15:30 IST

const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join('');
const sha256hex = async s => hex(await crypto.subtle.digest('SHA-256', enc.encode(s)));
function ctEq(a, b) {
  a = String(a); b = String(b);
  let d = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) d |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return d === 0;
}
async function hmac(key, msg) {
  const k = await crypto.subtle.importKey('raw', enc.encode(key), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return hex(await crypto.subtle.sign('HMAC', k, enc.encode(msg)));
}
async function makeToken(env) {
  const body = (Math.floor(Date.now() / 1e3) + MAX_AGE) + '.' + hex(crypto.getRandomValues(new Uint8Array(8)));
  return body + '.' + await hmac(env.SESSION_KEY, body);
}
async function validToken(env, tok) {
  if (!tok || !env.SESSION_KEY) return false;
  const p = tok.split('.');
  if (p.length !== 3) return false;
  const exp = parseInt(p[0], 10);
  if (!Number.isFinite(exp) || exp < Date.now() / 1e3) return false;
  return ctEq(await hmac(env.SESSION_KEY, p[0] + '.' + p[1]), p[2]);
}
function getCookie(req, name) {
  for (const part of (req.headers.get('Cookie') || '').split(/;\s*/)) {
    const i = part.indexOf('=');
    if (i > 0 && part.slice(0, i) === name) return part.slice(i + 1);
  }
  return null;
}
const escH = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function loginPage(msg, next, status) {
  const safeNext = next && next.startsWith('/') && !next.startsWith('//') ? next : '/';
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex"><meta name="theme-color" content="#0b0e11"><title>SMI India · Sign in</title>
<style>
@font-face{font-family:"JetBrains Mono";font-weight:600;src:url(/fonts/jetbrains-mono-latin-600-normal.woff2) format("woff2")}
@font-face{font-family:"JetBrains Mono";font-weight:800;src:url(/fonts/jetbrains-mono-latin-800-normal.woff2) format("woff2")}
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;background:#0b0e11;color:#d7dde5;font:14px Inter,system-ui,sans-serif;padding:16px}
form{width:100%;max-width:360px;background:#11151a;border:1px solid #232a33;border-top:2px solid #ff9933;border-radius:6px;padding:22px 20px 20px;box-shadow:0 10px 40px rgba(0,0,0,.5)}
.b{font:800 12px "JetBrains Mono",ui-monospace,Menlo,monospace;letter-spacing:.12em;color:#ff9933;text-transform:uppercase}
h1{font-size:17px;font-weight:600;margin:6px 0 18px;color:#eef2f6}
label{display:block;font:600 11px "JetBrains Mono",ui-monospace,monospace;letter-spacing:.08em;text-transform:uppercase;color:#8b97a6;margin:12px 0 6px}
input{width:100%;height:44px;padding:0 12px;background:#0b0e11;border:1px solid #2b3440;border-radius:4px;color:#eef2f6;font:16px "JetBrains Mono",ui-monospace,monospace;outline:none;-webkit-appearance:none}
input:focus{border-color:#ff9933}
button{width:100%;height:44px;margin-top:18px;background:#ff9933;border:0;border-radius:4px;color:#0b0e11;font:800 13px "JetBrains Mono",ui-monospace,monospace;letter-spacing:.06em;text-transform:uppercase;cursor:pointer}
.e{margin:12px 0 0;padding:8px 10px;border:1px solid #5a2a2a;background:#221315;color:#ff8a80;font-size:13px;border-radius:4px}
.f{margin-top:16px;font:11px "JetBrains Mono",ui-monospace,monospace;color:#5f6b7a}
</style></head><body><form method="post" action="/__login" autocomplete="on">
<div class="b">Smart Money Intel · India</div><h1>Sign in to the NSE terminal</h1>
<input type="hidden" name="next" value="${escH(safeNext)}">
<label for="u">Username</label><input id="u" name="username" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" required>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
${msg ? `<p class="e">${escH(msg)}</p>` : ''}<button type="submit">Sign in</button><div class="f">Restricted access. Sessions last 30 days.</div></form></body></html>`;
  return new Response(html, { status, headers: { 'Content-Type': 'text/html; charset=utf-8', ...NOSTORE } });
}

// ---------------------------------------------------------------- IST clock
const IST_FMT = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', weekday: 'short', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
function istClock(d) {
  const p = Object.fromEntries(IST_FMT.formatToParts(d).map(x => [x.type, x.value]));
  const wd = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].indexOf(p.weekday);
  const m = (parseInt(p.hour, 10) % 24) * 60 + parseInt(p.minute, 10);
  const weekday = wd >= 1 && wd <= 5;
  let phase = 'closed';
  if (weekday) {
    if (m >= 555 && m < 930) phase = 'open';            // 9:15-15:30
    else if (m >= 540 && m < 555) phase = 'pre';        // 9:00-9:15 pre-open
    else if (m >= 930 && m < 960) phase = 'post';       // 15:30-16:00 closing session
  }
  return { wd, m, phase, day: `${p.year}-${p.month}-${p.day}`, elapsed: Math.max(15, Math.min(SESSION_MIN, m - 555)) };
}

// ---------------------------------------------------------------- D1 helpers
async function kvGet(env, k) {
  const r = await env.DB.prepare('SELECT v FROM kv WHERE k = ?').bind(k).first();
  return r ? JSON.parse(r.v) : null;
}
async function kvPut(env, k, v) {
  await env.DB.prepare('INSERT INTO kv (k, v, ts) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v, ts = excluded.ts')
    .bind(k, JSON.stringify(v), Math.floor(Date.now() / 1e3)).run();
}

// ---------------------------------------------------------------- Yahoo quotes
async function yahooAuth(env, force) {
  let a = force ? null : await kvGet(env, 'yh_auth').catch(() => null);
  if (a && a.crumb && a.cookie && Date.now() - a.ts < 12 * 36e5) return a;
  const r1 = await fetch('https://fc.yahoo.com', { headers: { 'User-Agent': UA }, redirect: 'manual' });
  const cookie = (r1.headers.get('set-cookie') || '').split(';')[0];
  if (!cookie) throw new Error('yahoo cookie unavailable');
  const r2 = await fetch('https://query1.finance.yahoo.com/v1/test/getcrumb', { headers: { 'User-Agent': UA, Cookie: cookie } });
  const crumb = await r2.text();
  if (!r2.ok || !crumb || crumb.length > 40 || crumb.includes('<')) throw new Error('yahoo crumb unavailable ' + r2.status);
  a = { cookie, crumb, ts: Date.now() };
  await kvPut(env, 'yh_auth', a);
  return a;
}
async function yahooQuotes(syms, auth) {
  const u = 'https://query1.finance.yahoo.com/v7/finance/quote?symbols=' + encodeURIComponent(syms.join(',')) +
    '&fields=regularMarketPrice,regularMarketChangePercent,regularMarketVolume,regularMarketTime,regularMarketPreviousClose,marketState&crumb=' + encodeURIComponent(auth.crumb);
  const r = await fetch(u, { headers: { 'User-Agent': UA, Cookie: auth.cookie } });
  if (r.status === 401 || r.status === 403) { const e = new Error('yahoo ' + r.status); e.status = r.status; throw e; }
  if (!r.ok) throw new Error('yahoo ' + r.status);
  const j = await r.json();
  return (j.quoteResponse && j.quoteResponse.result) || [];
}

async function watchlist(env) {
  const r = await env.ASSETS.fetch(new Request('https://assets.local/data/watch.json'));
  if (!r.ok) return null;
  return r.json();
}

// ---------------------------------------------------------------- alert rules
const fmt = x => Number(x).toLocaleString('en-IN', { maximumFractionDigits: 2 });
const CALL = { 'STRONG ACCUMULATE': 'Strong accumulate', 'ACCUMULATE': 'Accumulate', 'WAIT FOR BETTER ENTRY': 'Wait for entry', 'SELL / EXIT': 'Sell / exit',
  'PARTIAL PROFIT BOOKING': 'Book partial', 'HOLD / DO NOT SELL YET': "Hold, don't sell", 'HOLD': 'Hold' };
function alertsFor(sym, q, L, clk) {
  const out = [];
  const px = q.px, chg = q.chg ?? 0;
  const buyish = L.dec === 'STRONG ACCUMULATE' || L.dec === 'ACCUMULATE' || L.dec === 'WAIT FOR BETTER ENTRY' || L.tier === 'EARLY';
  const holding = buyish || L.dec === 'HOLD / DO NOT SELL YET' || L.dec === 'HOLD';
  const call = L.tier === 'EARLY' ? 'Early starter' : (CALL[L.dec] || L.dec);
  if (buyish && px >= L.zl && px <= L.zh * 1.005)
    out.push(['Entered accumulate zone', 1, `Trading at ${fmt(px)} inside the ${fmt(L.zl)}–${fmt(L.zh)} zone. Call: ${call}, flow ${L.flow}.`]);
  if (px > L.bo && L.c <= L.bo && q.rvol >= 1.5 && L.dec !== 'SELL / EXIT')
    out.push(['Breakout', 1, `Above the ${fmt(L.bo)} breakout level on ${q.rvol.toFixed(1)}× projected volume. Call: ${call}.`]);
  if ((L.dec === 'STRONG ACCUMULATE' || L.dec === 'ACCUMULATE') && px >= L.t1)
    out.push(['Hit target 1', 2, `Reached ${fmt(px)}, at or above target 1 (${fmt(L.t1)}). Consider booking part.`]);
  if (holding && px < L.sup && L.c >= L.sup)
    out.push(['Broke support', 3, `Fell to ${fmt(px)}, below 40-day support at ${fmt(L.sup)}. Call was ${call}.`]);
  if (q.rvol >= 3 && Math.abs(chg) >= 0.02 && clk.m - 555 >= 15)
    out.push(['Volume spike', 2, `Projected volume ${q.rvol.toFixed(1)}× the 50-day average with price ${(chg * 100).toFixed(1)}%.`]);
  if (L.exb === 'EXIT' && chg <= -0.03)
    out.push(['Exit trigger', 3, `Down ${(chg * 100).toFixed(1)}% today; the exit-risk model already flags this stock.`]);
  if (buyish && chg <= -0.05)
    out.push(['Sharp drop', 3, `Down ${(chg * 100).toFixed(1)}% today at ${fmt(px)}. Call was ${call}; re-check the downside.`]);
  return out;
}

async function monitor(env, when) {
  const clk = istClock(when);
  const minuteIdx = Math.floor(when.getTime() / 6e4);
  const every = clk.phase === 'open' ? 1 : (clk.phase === 'pre' || clk.phase === 'post') ? 5 : 30;
  if (minuteIdx % every !== 0) return { skipped: true };
  const prev = await kvGet(env, 'live').catch(() => null);
  // NSE holiday: market state stays CLOSED during session hours -> check only every 15 minutes
  if (clk.phase === 'open' && prev && prev.market_state === 'CLOSED' && prev.day === clk.day && minuteIdx % 15 !== 0) return { skipped: true, why: 'holiday?' };
  const w = await watchlist(env);
  if (!w) return { skipped: true, why: 'no watchlist yet' };
  const syms = [...new Set([...(w.indices || []), ...(w.symbols || [])])].slice(0, 400);
  let auth = await yahooAuth(env, false);
  const chunks = [];
  for (let i = 0; i < syms.length; i += 200) chunks.push(syms.slice(i, i + 200));
  let res;
  try { res = await Promise.all(chunks.map(c => yahooQuotes(c, auth))); }
  catch (e) {
    if (e.status === 401 || e.status === 403) { auth = await yahooAuth(env, true); res = await Promise.all(chunks.map(c => yahooQuotes(c, auth))); }
    else throw e;
  }
  const quotes = {}, indices = {}, states = {};
  let newest = 0;
  for (const q of res.flat()) {
    const sym = q.symbol, pr = q.regularMarketPrice;
    if (!sym || !(pr > 0)) continue;
    states[q.marketState || ''] = (states[q.marketState || ''] || 0) + 1;
    const pc = q.regularMarketPreviousClose;
    const chg = pc > 0 ? pr / pc - 1 : (q.regularMarketChangePercent != null ? q.regularMarketChangePercent / 100 : null);
    if (sym.startsWith('^')) { indices[sym] = { last: pr, d1: chg, t: q.regularMarketTime }; continue; }
    const L = (w.levels || {})[sym.replace(/\.NS$/, '')] || {};
    const vol = q.regularMarketVolume || 0;
    const rvol = L.v50 > 0 && vol ? (clk.phase === 'open' ? vol / L.v50 * (SESSION_MIN / clk.elapsed) : vol / L.v50) : null;
    quotes[sym] = { px: +pr.toFixed(2), chg: chg == null ? null : +chg.toFixed(5), vol, rvol: rvol == null ? null : +rvol.toFixed(2), t: q.regularMarketTime || 0 };
    if ((q.regularMarketTime || 0) > newest) newest = q.regularMarketTime;
  }
  const top = Object.entries(states).sort((a, b) => b[1] - a[1])[0];
  const live = { asof: when.toISOString(), day: clk.day, phase: clk.phase, market_state: top ? top[0] : '', n: Object.keys(quotes).length,
    newest_trade_utc: newest ? new Date(newest * 1e3).toISOString() : null, scan_asof: w.asof, indices, quotes };
  await kvPut(env, 'live', live);
  // alerts only from fresh in-session prints (not on holidays / stale quotes)
  const fresh = newest && (when.getTime() / 1e3 - newest) < 20 * 60;
  let fired = 0;
  if ((clk.phase === 'open' || clk.phase === 'post') && fresh) {
    const ts = Math.floor(when.getTime() / 1e3);
    const stmts = [];
    const add = (t, kind, sev, px, msg) => stmts.push(env.DB.prepare('INSERT OR IGNORE INTO alerts (id, day, ts, t, kind, px, msg, sev) VALUES (?, ?, ?, ?, ?, ?, ?, ?)')
      .bind(`${clk.day}|${t}|${kind}`, clk.day, ts, t, kind, px, msg, sev));
    for (const [sym, q] of Object.entries(quotes)) {
      const L = (w.levels || {})[sym.replace(/\.NS$/, '')];
      if (!L || q.t < when.getTime() / 1e3 - 20 * 60) continue;
      for (const [kind, sev, msg] of alertsFor(sym, q, L, clk)) add(sym, kind, sev, q.px, msg);
    }
    const nf = indices['^NSEI'], vx = indices['^INDIAVIX'];
    if (nf && Math.abs(nf.d1) >= 0.015) add('NIFTY 50', nf.d1 > 0 ? 'Nifty up sharply' : 'Nifty down sharply', 2, nf.last, `Nifty 50 ${(nf.d1 * 100).toFixed(2)}% at ${fmt(nf.last)}.`);
    if (vx && vx.d1 >= 0.10) add('INDIA VIX', 'Volatility spike', 3, vx.last, `India VIX up ${(vx.d1 * 100).toFixed(1)}% to ${fmt(vx.last)}. Expect wider swings; size down.`);
    for (let i = 0; i < stmts.length; i += 50) {
      const r = await env.DB.batch(stmts.slice(i, i + 50));
      fired += r.reduce((s, x) => s + ((x.meta && x.meta.changes) || 0), 0);
    }
  }
  if (clk.phase === 'post' && clk.m === 955) await env.DB.prepare('DELETE FROM alerts WHERE ts < ?').bind(Math.floor(Date.now() / 1e3) - 21 * 86400).run();
  return { ok: true, n: live.n, fired };
}

// ---------------------------------------------------------------- entry points
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      const when = new Date(event.scheduledTime || Date.now());
      try { await monitor(env, when); }
      catch (e) { try { await kvPut(env, 'live_err', { utc: new Date().toISOString(), err: String((e && e.message) || e).slice(0, 200) }); } catch (_) { /* ignore */ } }
    })());
  },
  async fetch(request, env) {
    const url = new URL(request.url);
    const configured = !!(env.AUTH_USER && env.AUTH_PASS_HASH && env.SESSION_KEY);
    if (url.pathname === '/__health') {
      // public, no market data: used by CI and uptime checks
      let liveAge = null, phase = null, err = null, alertsToday = null, scan = null;
      try {
        const l = await env.DB.prepare("SELECT ts, json_extract(v, '$.phase') AS ph, json_extract(v, '$.day') AS day FROM kv WHERE k = 'live'").first();
        if (l) { liveAge = Math.floor(Date.now() / 1e3) - l.ts; phase = l.ph; const a = await env.DB.prepare('SELECT COUNT(*) AS n FROM alerts WHERE day = ?').bind(l.day).first(); alertsToday = a ? a.n : 0; }
        const e = await env.DB.prepare("SELECT v FROM kv WHERE k = 'live_err'").first();
        if (e) err = JSON.parse(e.v).utc;
        const m = await env.ASSETS.fetch(new Request('https://assets.local/data/meta.json'));
        if (m.ok) { const mj = await m.json(); scan = { generated_utc: mj.generated_utc, asof: mj.asof_bar, mode: mj.mode, stocks: mj.universe && mj.universe.passed }; }
      } catch (e) { /* report what we have */ }
      return new Response(JSON.stringify({ gate: configured, live_age_s: liveAge, live_phase: phase, alerts_today: alertsToday, last_cron_error_utc: err, scan }),
        { headers: { 'Content-Type': 'application/json', ...NOSTORE } });
    }
    if (url.pathname === '/__login' && request.method === 'POST') {
      let user = '', pass = '', next = '/';
      try { const f = await request.formData(); user = String(f.get('username') || ''); pass = String(f.get('password') || ''); next = String(f.get('next') || '/'); } catch (e) { /* empty */ }
      const okU = configured && ctEq(user.trim().toLowerCase(), String(env.AUTH_USER).toLowerCase());
      const okP = configured && ctEq(await sha256hex(pass), env.AUTH_PASS_HASH);
      if (!(okU && okP)) { await new Promise(r => setTimeout(r, 1500)); return loginPage('That username and password do not match.', next, 401); }
      const dest = next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/__') ? next : '/';
      return new Response(null, { status: 303, headers: { Location: dest, 'Set-Cookie': `${COOKIE}=${await makeToken(env)}; Max-Age=${MAX_AGE}; Path=/; HttpOnly; Secure; SameSite=Lax`, ...NOSTORE } });
    }
    if (url.pathname === '/__logout') return new Response(null, { status: 303, headers: { Location: '/', 'Set-Cookie': `${COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Lax`, ...NOSTORE } });
    if (url.pathname.startsWith('/fonts/')) return env.ASSETS.fetch(request);   // login page fonts
    if (!await validToken(env, getCookie(request, COOKIE))) {
      const wantsHtml = request.method === 'GET' && (request.headers.get('Accept') || '').includes('text/html');
      return wantsHtml ? loginPage('', url.pathname + url.search, 401)
        : new Response('Unauthorized', { status: 401, headers: { 'Content-Type': 'text/plain; charset=utf-8', ...NOSTORE } });
    }
    if (url.pathname === '/api/live') {
      const live = await kvGet(env, 'live').catch(() => null);
      const since = Math.floor(Date.now() / 1e3) - 36 * 3600;
      const rs = await env.DB.prepare('SELECT ts, t, kind, px, msg, sev FROM alerts WHERE ts >= ? ORDER BY ts DESC LIMIT 300').bind(since).all().catch(() => ({ results: [] }));
      return new Response(JSON.stringify({ live, alerts: rs.results || [] }), { headers: { 'Content-Type': 'application/json', ...NOSTORE } });
    }
    const res = await env.ASSETS.fetch(request);
    const h = new Headers(res.headers);
    h.set('Cache-Control', 'private, no-cache');
    h.delete('Access-Control-Allow-Origin');
    if ((h.get('Content-Type') || '').includes('text/html') && res.status === 200) {
      return new HTMLRewriter().on('body', { element(el) {
        el.append('<a href="/__logout" style="position:fixed;right:max(10px,env(safe-area-inset-right));bottom:max(10px,env(safe-area-inset-bottom));z-index:30;font:600 11px 'JetBrains Mono',ui-monospace,Menlo,monospace;letter-spacing:.08em;text-transform:uppercase;color:#ff9933;background:rgba(17,21,26,.92);border:1px solid #3a2f1a;border-radius:4px;padding:6px 10px;text-decoration:none">Logout</a>', { html: true });
      } }).transform(new Response(res.body, { status: res.status, headers: h }));
    }
    return new Response(res.body, { status: res.status, statusText: res.statusText, headers: h });
  },
};
