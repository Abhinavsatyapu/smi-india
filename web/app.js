/* SMI India terminal - vanilla JS, no build step. Scan data: ./data/*.json (nightly). Live: /api/live (Cloudflare cron, every minute in NSE hours). */
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const D = { meta: null, rows: [], by: {}, regime: null, sectors: [], flows: null, early: null, runlog: null, ml: null, live: null, alerts: [] };
const PH = { 0: 'Markdown', 1: 'Distribution', 2: 'Confirmed acc.', 3: 'Late acc.', 4: 'Early acc.', 5: 'Markup', 6: '—' };
const DEC_CLASS = { 'STRONG ACCUMULATE': 'b-sa', 'ACCUMULATE': 'b-a', 'WAIT FOR BETTER ENTRY': 'b-w', 'DO NOT ACCUMULATE': 'b-dna',
  'HOLD': 'b-h', 'HOLD / DO NOT SELL YET': 'b-hd', 'PARTIAL PROFIT BOOKING': 'b-pp', 'SELL / EXIT': 'b-s' };
const DEC_ICON = { 'STRONG ACCUMULATE': '●●', 'ACCUMULATE': '●', 'WAIT FOR BETTER ENTRY': '◐', 'DO NOT ACCUMULATE': '○', 'HOLD': '■',
  'HOLD / DO NOT SELL YET': '■■', 'PARTIAL PROFIT BOOKING': '▼', 'SELL / EXIT': '✕' };
const DEC_ORDER = ['STRONG ACCUMULATE', 'ACCUMULATE', 'WAIT FOR BETTER ENTRY', 'HOLD / DO NOT SELL YET', 'HOLD', 'DO NOT ACCUMULATE', 'PARTIAL PROFIT BOOKING', 'SELL / EXIT'];

// ---------- formatting (₹, Indian digit grouping, crore) ----------
const isN = v => v !== null && v !== undefined && v !== '' && Number.isFinite(+v);
const f2 = (v, d = 2) => isN(v) ? (+v).toFixed(d) : '—';
const px = v => !isN(v) ? '—' : (+v).toLocaleString('en-IN', { minimumFractionDigits: +v >= 1000 ? 1 : 2, maximumFractionDigits: +v >= 1000 ? 1 : 2 });
const pct = (v, d = 1, sign = true) => !isN(v) ? '—' : ((sign && v > 0 ? '+' : '') + (v * 100).toFixed(d) + '%');
const cls = v => !isN(v) ? 'dim' : (v > 0 ? 'pos' : (v < 0 ? 'neg' : ''));
const int = v => isN(v) ? Math.round(+v).toLocaleString('en-IN') : '—';
const crore = v => { if (!isN(v)) return '—'; const c = v / 1e7; return Math.abs(c) >= 1e5 ? '₹' + (c / 1e5).toFixed(2) + 'L cr' : Math.abs(c) >= 100 ? '₹' + Math.round(c).toLocaleString('en-IN') + ' cr' : '₹' + c.toFixed(1) + ' cr'; };
const crNet = v => isN(v) ? `<span class="${cls(v)}">${v >= 0 ? '+' : '−'}₹${Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: 0 })} cr</span>` : '—';
const qty = v => { if (!isN(v)) return '—'; const a = Math.abs(v); return a >= 1e7 ? (v / 1e7).toFixed(2) + ' cr' : a >= 1e5 ? (v / 1e5).toFixed(2) + ' L' : int(v); };
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const badge = d => `<span class="badge ${DEC_CLASS[d] || ''}">${DEC_ICON[d] || ''} ${esc(d)}</span>`;
const phb = p => `<span class="ph-b ph-${p}">${PH[p] ?? '—'}</span>`;
const scoreBar = (v, color) => `<div class="cellbar"><span>${isN(v) ? (+v).toFixed(0) : '—'}</span><div class="bar"><i style="width:${Math.max(0, Math.min(100, +v || 0))}%;background:${color}"></i></div></div>`;
const accBar = v => scoreBar(v, v >= 60 ? 'var(--green)' : v >= 45 ? '#7ee7b8' : '#3b4a5c');
const distBar = v => scoreBar(v, v >= 55 ? 'var(--red)' : v >= 40 ? 'var(--orange)' : '#3b4a5c');
const flowBar = v => scoreBar(v, v >= 40 ? 'var(--saffron)' : v >= 20 ? '#c77a2c' : '#3b4a5c');
const pdc = v => !isN(v) ? '<span class="dim">—</span>' : `<span class="${v >= 0.5 ? 'neg' : v >= 0.35 ? 'amb' : 'pos'}">${(v * 100).toFixed(0)}%</span>`;
const rrf = v => !isN(v) ? '<span class="dim">—</span>' : `<span class="${v >= 2 ? 'pos' : v >= 1.2 ? 'amb' : 'neg'}">${(+v).toFixed(1)}</span>`;
const tsOf = u => !u ? NaN : Date.parse(u.endsWith('Z') || u.includes('+') ? u : u + 'Z');
const istFmt = iso => { if (!iso) return '—'; const d = new Date(tsOf(iso)); return d.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }) + ' IST'; };
const istTime = ts => new Date(ts * 1000).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false });
function fmtAge(ms) { if (!Number.isFinite(ms)) return '—'; const s = Math.max(0, Math.round(ms / 1000)); if (s < 90) return s + 's'; const m = Math.round(s / 60); if (m < 120) return m + 'm'; const h = s / 3600; if (h < 48) return h.toFixed(1) + 'h'; return Math.round(h / 24) + 'd'; }
const sym = t => String(t || '').replace(/\.NS$/, '');

async function j(path) { const r = await fetch(path, { cache: 'no-cache' }); if (!r.ok) throw new Error(path + ' ' + r.status); return r.json(); }

// ---------- boot ----------
(async function boot() {
  try {
    const [meta, scan, regime, sectors] = await Promise.all([j('data/meta.json'), j('data/scan.json'), j('data/regime.json'), j('data/sectors.json')]);
    setData(meta, scan, regime, sectors);
  } catch (e) {
    $('#main').innerHTML = `<div class="callout red">Scan data is not published yet (${esc(e.message)}). The full NSE scan runs every weekday at 20:00 IST; the first run builds 3 years of history and takes about an hour.</div>`;
    return;
  }
  renderHeader(); renderGate(); renderKPIs(); renderTape(); initTabs(); initSearch(); initKeys();
  const opt = (k, p) => j(p).then(v => { D[k] = v; renderKPIs(); if (cur === 'flow' && k === 'flows') renderFlow(); if (cur === 'early' && k === 'early') renderEarly(); }).catch(() => {});
  opt('flows', 'data/flows.json'); opt('early', 'data/early.json'); opt('ml', 'data/ml.json');
  j('data/runlog.json').then(b => { D.runlog = b; }).catch(() => {});
  const h = location.hash.slice(1); const [tab, t] = h.split('/'); showTab(RENDER[tab] ? tab : 'overview'); if (t) openTicker(t);
  loadLive(); setInterval(loadLive, 30000);
  setInterval(refreshData, 5 * 60 * 1000);
  setInterval(() => { renderAgeCard(); checkStale(); }, 10000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { loadLive(); refreshData(); } });
})();

function setData(meta, scan, regime, sectors) {
  const rows = scan.rows.map(r => Object.fromEntries(scan.cols.map((c, i) => [c, r[i]])));
  rows.forEach(r => { r.cat = cats(r); });
  const by = {}; rows.forEach(r => by[r.t] = r);
  Object.assign(D, { meta, regime, sectors: sectors || [], rows, by });
}
const CATS = ['Early-stage accumulation', 'Confirmed institutional interest', 'Delivery surge', 'Promoter / insider buying', 'F&O long buildup', 'Small & micro caps', 'High-risk speculative'];
function cats(r) {
  const c = [];
  if (r.ph === 4 || r.tier === 'EARLY') c.push(CATS[0]);
  if (r.ph === 2 || r.ph === 3 || r.flow >= 30) c.push(CATS[1]);
  if (isN(r.dpr) && r.dpr >= 1.3) c.push(CATS[2]);
  if ((r.insb || 0) > 0 || (isN(r.promc) && r.promc >= 1)) c.push(CATS[3]);
  if (r.oib === 'Long buildup') c.push(CATS[4]);
  if (!['Large', 'Mid'].includes(r.sz)) c.push(CATS[5]);
  if ((isN(r.pled) && r.pled >= 20) || (!['Large', 'Mid'].includes(r.sz) && r.px < 50) || (isN(r.pd10_60) && r.pd10_60 >= 0.5)) c.push(CATS[6]);
  return c;
}

let _refreshing = false;
async function refreshData() {
  if (_refreshing || !D.meta) return; _refreshing = true;
  try {
    const meta = await j('data/meta.json');
    if (meta.generated_utc === D.meta.generated_utc) return;
    const [scan, regime, sectors] = await Promise.all([j('data/scan.json'), j('data/regime.json'), j('data/sectors.json')]);
    setData(meta, scan, regime, sectors);
    await Promise.all([['flows', 'data/flows.json'], ['early', 'data/early.json'], ['ml', 'data/ml.json'], ['runlog', 'data/runlog.json']].map(([k, p]) => j(p).then(v => { D[k] = v; }).catch(() => {})));
    Object.keys(rendered).forEach(k => delete rendered[k]);
    applyLive(); renderHeader(); renderGate(); renderTape(); renderKPIs();
    const y = window.scrollY; RENDER[cur](); rendered[cur] = true; window.scrollTo(0, y);
  } catch (e) { /* keep showing the last good data */ } finally { _refreshing = false; }
}

// ---------- tabs ----------
let cur = 'overview';
const rendered = {};
const RENDER = { overview: () => renderOverview(), scanner: () => renderScanner(), alerts: () => renderAlerts(), early: () => renderEarly(), flow: () => renderFlow(), heat: () => renderTreemap(),
  risk: () => renderRisk(), dist: () => renderDist(), radar: () => renderRadar(), watch: () => renderWatch(), method: () => renderMethod(), status: () => renderStatus() };
function initTabs() { $$('#tabs button').forEach(b => b.onclick = () => showTab(b.dataset.tab)); }
function showTab(t) {
  if (!$('#tab-' + t)) return;
  cur = t; $$('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === t));
  $$('.tab').forEach(s => s.classList.toggle('on', s.id === 'tab-' + t));
  if (!rendered[t] || t === 'watch' || t === 'alerts' || t === 'status') { RENDER[t](); rendered[t] = true; }
  history.replaceState(null, '', '#' + t);
  window.scrollTo(0, 0);
}

function renderHeader() {
  const m = D.meta;
  $('#stamp').innerHTML = `AS-OF BAR <b>${esc(m.asof_bar)}</b> (NSE close) · BUILT <b>${esc(m.generated_ist)}</b><br>${int(m.universe.passed)} ANALYZED / ${int(m.universe.discovered)} LISTED`;
}

function renderGate() {
  const r = D.regime || {}, m = D.meta || {};
  const off = m.rules && m.rules.regime_gate === false;
  const open = off || !!r.gate_ok;
  $('#gate').innerHTML = `<div class="gate ${open ? 'open' : 'closed'}" role="status"><span class="gs">${off ? 'ACCUMULATION GATE OFF' : open ? 'ACCUMULATION GATE OPEN' : 'ACCUMULATION GATE CLOSED'}</span>
    <span class="gw">${open ? 'New ACCUMULATE calls allowed' : 'No new ACCUMULATE calls until Nifty 500 is above its 50- &amp; 200-DMA with ≥45% of liquid stocks above their 50-DMA. Early starters and holds still update'} · rules: score band <b class="amb">${esc((m.rules || {}).acc_band || '55-60')}</b> · ${esc(r.label || '')}</span></div>`;
}

// ---------- live monitor (Cloudflare cron -> D1) ----------
let liveBusy = false;
async function loadLive() {
  if (liveBusy || document.hidden) return; liveBusy = true;
  let R = null;
  try { R = await j('api/live?ts=' + Date.now()); } catch { R = null; }
  liveBusy = false;
  D.live = (R && R.live) || null; D.alerts = (R && R.alerts) || D.alerts || [];
  if (!D.meta) return;
  applyLive(); renderKPIs(); updateTape(); checkStale();
  if (cur === 'alerts') renderAlerts();
  if (cur === 'overview' && rendered.overview) drawOvAlerts();
}
function applyLive() {
  const L = D.live; if (!L) return;
  const open = L.phase === 'open' || L.phase === 'post';
  Object.entries(L.quotes || {}).forEach(([t, q]) => { const r = D.by[sym(t)]; if (!r || !isN(q.px)) return; r._eod = r._eod ?? r.px; r.px = q.px; if (isN(q.chg)) r.c1 = q.chg; if (isN(q.rvol)) r.rvol = q.rvol; r._live = open; });
  Object.entries(L.indices || {}).forEach(([s, q]) => { const x = (D.regime.indices || {})[s]; if (x && isN(q.last)) { x.last = q.last; if (isN(q.d1)) x.d1 = q.d1; } });
}
function nseOpenNow(d = new Date()) {
  const ist = new Date(d.toLocaleString('en-US', { timeZone: 'Asia/Kolkata' })); const wd = ist.getDay(), m = ist.getHours() * 60 + ist.getMinutes();
  return wd >= 1 && wd <= 5 && m >= 555 && m < 930;
}
function ageParts() {
  const L = D.live, now = Date.now();
  const qAge = L ? now - tsOf(L.asof) : NaN, sAge = D.meta ? now - tsOf(D.meta.generated_utc) : NaN;
  const wd = new Date().getUTCDay(); const sLim = (wd === 0 || wd === 1 || wd === 6) ? 74 * 3.6e6 : 30 * 3.6e6;
  const qCls = !L ? 'dim' : L.phase === 'open' ? (qAge <= 150e3 ? 'pos' : qAge <= 360e3 ? 'amb' : 'neg') : (qAge <= 40 * 60e3 ? 'pos' : 'amb');
  return { L, qAge, sAge, qCls, sCls: sAge <= sLim ? 'pos' : sAge <= sLim * 1.5 ? 'amb' : 'neg' };
}
function renderAgeCard() {
  const el = $('#kpi-age'); if (!el || !D.meta) return; const a = ageParts();
  const qTxt = !a.L ? 'n/a' : a.L.phase === 'closed' ? 'mkt closed' : fmtAge(a.qAge);
  el.querySelector('.v').innerHTML = `<span class="${a.qCls}">Quotes ${qTxt}</span><br><span class="${a.sCls}" style="font-size:.78em">Scan ${fmtAge(a.sAge)}</span>`;
  el.querySelector('.s').textContent = `${a.L && a.L.newest_trade_utc && a.L.phase !== 'closed' ? 'last trade ' + fmtAge(Date.now() - tsOf(a.L.newest_trade_utc)) + ' ago · ' : ''}bar ${D.meta.asof_bar}`;
}
function checkStale() {
  const el = $('#stale'); if (!el || !D.meta) return; const msgs = []; let level = 'ok';
  const a = ageParts(), L = a.L;
  const hrs = a.sAge / 3.6e6, wd = new Date().getUTCDay(), limit = (wd === 0 || wd === 1 || wd === 6) ? 74 : 30;
  if (hrs > limit) { msgs.push(`⚠ Daily scan data is ${hrs.toFixed(0)}h old (expected ≤ ${limit}h). The last scheduled scan may have failed — see the Status tab.`); level = hrs > limit * 2 ? 'red' : 'amb'; }
  if (nseOpenNow() || (L && L.phase === 'open')) {
    if (!L) { msgs.push('Live monitor unavailable — prices shown are the last scan close.'); if (level === 'ok') level = 'amb'; }
    else if (a.qCls !== 'pos') { msgs.push(`Live prices are ${fmtAge(a.qAge)} old (expected every minute in session).`); level = a.qCls === 'neg' ? 'red' : 'amb'; }
    else msgs.push(`LIVE · NSE session · ${L.n} watchlist names + indices checked every minute · ${(D.alerts || []).filter(x => x.ts * 1000 > Date.now() - 86400e3).length} alerts today`);
  }
  el.style.display = msgs.length ? 'block' : 'none'; el.className = 'stale' + (level === 'red' ? ' red' : level === 'ok' ? ' ok' : ''); el.innerHTML = msgs.map(esc).join('<br>');
}

// ---------- KPI grid ----------
function renderKPIs() {
  const m = D.meta, r = D.regime, rows = D.rows; if (!m) return;
  const cnt = d => (m.decision_counts || {})[d] || 0;
  const tierN = t => rows.filter(x => x.tier === t).length;
  const regCol = { 'Risk-on': 'pos', 'Bullish trend': 'pos', 'Sideways / choppy': 'amb', 'Bearish trend': 'neg', 'Risk-off': 'neg', 'High-volatility': 'neg' }[r.label] || '';
  const b = r.breadth || {}, ix = r.indices || {};
  const distw = rows.filter(x => x.ph === 1 || x.dec === 'PARTIAL PROFIT BOOKING').length, mk = rows.filter(x => x.ph === 0).length;
  const exitN = rows.filter(x => x.exb === 'EXIT' && /HOLD|ACCUM|PROFIT/.test(x.dec || '') && !/^DO NOT/.test(x.dec || '')).length;
  const watchN = rows.filter(x => x.exb === 'WATCH').length;
  const fd = r.fii_dii || [], lf = fd[fd.length - 1] || {};
  const poi = (r.participant_oi || {}).FII, nio = (r.index_oi || {}).NIFTY;
  const vix = ix['^INDIAVIX']?.last;
  const live = D.live && D.live.phase === 'open';
  const today = (D.alerts || []).filter(x => x.ts * 1000 > Date.now() - 86400e3);
  const k = [
    ['Regime', `<span class="${regCol}">${esc(r.label)}</span>`, esc(r.guidance)],
    ['Breadth >50 / >200', `${pct(b.pct_above50, 0, false)} / ${pct(b.pct_above200, 0, false)}`, `A/D ${int(b.adv)}:${int(b.dec)} · NH ${b.new_highs} NL ${b.new_lows}`],
    ['India VIX', isN(vix) ? `<span class="${vix >= 22 ? 'neg' : vix >= 16 ? 'amb' : 'pos'}">${f2(vix, 2)}</span>` : '—', live ? 'live' : 'EOD'],
    ['Early / Confirmed', `<span class="pos">${tierN('EARLY')}</span> / ${tierN('CONFIRMED')}`, `${cnt('STRONG ACCUMULATE') + cnt('ACCUMULATE')} accumulate · ${rows.filter(x => x.ph === 4).length} early-phase`],
    ['Distribution', `<span class="neg">${distw}</span> / ${mk}`, 'distribution / markdown'],
    ['Exit alerts', `<span class="${exitN ? 'neg' : 'dim'}">${exitN}</span> / <span class="amb">${watchN}</span>`, 'EXIT on held/accumulate names / WATCH'],
    ['FII / DII cash · ₹ cr', lf.date ? `<span class="${cls(lf.FII)}">${isN(lf.FII) ? (lf.FII >= 0 ? '+' : '−') + int(Math.abs(lf.FII)) : '—'}</span> <span class="dim">/</span> <span class="${cls(lf.DII)}">${isN(lf.DII) ? (lf.DII >= 0 ? '+' : '−') + int(Math.abs(lf.DII)) : '—'}</span>` : '<span class="dim">—</span>', lf.date ? `FII / DII net · NSE provisional · ${esc(lf.date)}` : 'arrives with the evening scan'],
    ['FII index futures', poi ? `<span class="${poi.idx_fut_long_pct >= 0.5 ? 'pos' : 'neg'}">${pct(poi.idx_fut_long_pct, 0, false)} long</span>` : '<span class="dim">—</span>', poi && isN(poi.idx_fut_long_pct_5d_ago) ? `5d ago ${pct(poi.idx_fut_long_pct_5d_ago, 0, false)} · participant OI` : 'participant-wise OI'],
    ['Nifty PCR (OI)', nio ? `<span class="${nio.pcr >= 1.2 ? 'pos' : nio.pcr <= 0.7 ? 'neg' : 'amb'}">${f2(nio.pcr, 2)}</span>` : '<span class="dim">—</span>', nio ? `futures OI 5d ${pct(nio.oi_chg5)} · ${esc(nio.buildup || 'no clear buildup')}` : 'F&O bhavcopy'],
    ['Smart-money flow', `<span style="color:var(--saffron)">${rows.filter(x => x.flow >= 25).length}</span>`, 'flow score ≥ 25 (delivery · deals · promoter · OI)'],
  ];
  for (const s of ['^NSEI', '^NSEBANK']) { const q = ix[s]; if (q && isN(q.last)) k.push([`${esc(q.name)} · 1D`, `${px(q.last)} <span class="${cls(q.d1)}" style="font-size:.72em">${pct(q.d1)}</span>`, `${live ? 'live · ' : ''}5D ${pct(q.d5)}${q.above200 === false ? ' · below 200DMA' : q.above200 === true ? ' · above 200DMA' : ''}`]); }
  const pd = rows.map(x => x.pd10_20).filter(isN).sort((a, z) => a - z);
  if (pd.length) { const med = pd[Math.floor(pd.length / 2)]; k.push(['ML downside · median', `<span class="${med >= 0.35 ? 'neg' : med >= 0.25 ? 'amb' : ''}">${pct(med, 1, false)}</span>`, `P(≥10% drop, 20d) · ${pd.filter(v => v >= 0.5).length} names ≥ 50%`]); }
  k.push(['Delivery surges', `<span class="pos">${rows.filter(x => isN(x.dpr) && x.dpr >= 1.3 && x.c5 > 0).length}</span>`, 'delivery 5d ≥ 1.3× its 20d avg, price up']);
  const ts = (D.sectors || []).filter(x => x.n >= 5 && x.sector !== 'Unclassified').sort((a, z) => z.acc_avg - a.acc_avg)[0];
  if (ts) k.push(['Top sector · accum', `<span style="font-size:.78em">${esc(ts.sector)}</span>`, `avg accum ${f2(ts.acc_avg, 1)} · ${ts.n} names`]);
  const topA = rows.filter(x => isN(x.acc)).sort((a, z) => z.acc - a.acc).slice(0, 3);
  if (topA.length === 3) k.push(['Top accumulation', '<span style="font-size:.82em">' + topA.map(x => `<a class="kt" data-t="${esc(x.t)}">${esc(x.t)}</a> <span class="pos">${Math.round(x.acc)}</span>`).join('<span class="dim"> · </span>') + '</span>', 'accumulation score 0-100 · tap a symbol']);
  k.push(['Live alerts today', `<span class="${today.some(x => x.sev === 3) ? 'neg' : today.length ? 'amb' : 'dim'}">${today.length}</span>`, `${today.filter(x => x.sev === 3).length} risk · ${today.filter(x => x.sev === 1).length} entry · monitor every minute in session`]);
  const u = m.universe || {};
  k.push(['Coverage', `${int(u.passed)} <span class="dim" style="font-size:.72em">/ ${int(u.discovered)}</span>`, 'liquid (≥₹20, ≥₹3 cr/day) / NSE listings']);
  k.push(['Data age', '', '', 'kpi-age']);
  $('#kpis').innerHTML = k.map(([l, v, s, id]) => `<div class="kpi"${id ? ` id="${id}"` : ''}><div class="l">${l}</div><div class="v">${v}</div><div class="s" title="${esc((s || '').replace(/<[^>]+>/g, ''))}">${s || ''}</div></div>`).join('');
  $$('#kpis .kt').forEach(a => a.onclick = () => openTicker(a.dataset.t));
  renderAgeCard();
}

// ---------- generic sortable table (US engine) ----------
function table(el, cols, rows, opts = {}) {
  const state = el._st || { key: opts.sort || null, dir: opts.dir || -1, page: 0 };
  el._st = state;
  const per = opts.per || 0;
  const draw = () => {
    let rs_ = rows.slice();
    if (state.f) { const q = state.f.toLowerCase(); rs_ = rs_.filter(r => [r.t, r.n, r.sec, r.dec, r.client, r.who, r.acquirer, r.kind, r.msg].some(v => v && String(v).toLowerCase().includes(q))); }
    if (state.key) { const c = cols.find(c => c.k === state.key); const g = c ? (c.sv || (r => r[c.k])) : (r => r[state.key]);
      rs_.sort((a, b) => { const x = g(a), y = g(b); if (x === y) return 0; if (x === null || x === undefined || Number.isNaN(x)) return 1; if (y === null || y === undefined || Number.isNaN(y)) return -1; return (x > y ? 1 : -1) * state.dir; }); }
    const total = rs_.length; let pages = 1;
    if (per) { pages = Math.max(1, Math.ceil(total / per)); state.page = Math.min(state.page, pages - 1); rs_ = rs_.slice(state.page * per, state.page * per + per); }
    const fbar = rows.length >= 15 && !opts.nofilter ? `<div class="tfilter"><input placeholder="filter rows…" value="${esc(state.f || '')}" spellcheck="false" aria-label="Filter rows"><span>${rs_.length.toLocaleString('en-IN')} / ${rows.length.toLocaleString('en-IN')}</span></div>` : '';
    el.innerHTML = fbar + `<div class="scroll" style="${opts.maxh ? `max-height:${opts.maxh}px` : ''}"><table class="t"><thead><tr>${cols.map(c => `<th class="${c.l ? 'l' : ''} ${c.cls || ''} ${state.key === c.k ? 'sorted' : ''}" data-k="${c.k}" title="${esc(c.tip || '')}">${c.h}${state.key === c.k ? (state.dir > 0 ? ' ▲' : ' ▼') : ''}</th>`).join('')}</tr></thead><tbody>${rs_.map(r => `<tr data-t="${esc(r.t || '')}">${cols.map(c => `<td class="${c.l ? 'l' : ''} ${c.cls || ''}"${c.bg ? ` style="background:${c.bg(r)}"` : ''}>${c.f ? c.f(r) : esc(r[c.k])}</td>`).join('')}</tr>`).join('') || `<tr><td class="l dim" colspan="${cols.length}">${esc(opts.empty || 'No rows match.')}</td></tr>`}</tbody></table></div>` +
      (per && pages > 1 ? `<div class="pager">${total.toLocaleString('en-IN')} rows · page ${state.page + 1}/${pages} <button class="btn" data-p="-1">‹ Prev</button><button class="btn" data-p="1">Next ›</button></div>` : (per ? `<div class="pager">${total.toLocaleString('en-IN')} rows</div>` : ''));
    const fi = $('.tfilter input', el); if (fi) { fi.oninput = () => { state.f = fi.value; const pos = fi.selectionStart; draw(); const n = $('.tfilter input', el); n.focus(); n.setSelectionRange(pos, pos); }; }
    $$('th', el).forEach(th => th.onclick = () => { const k = th.dataset.k; if (state.key === k) state.dir *= -1; else { state.key = k; state.dir = -1; } state.page = 0; draw(); });
    $$('tbody tr', el).forEach(tr => tr.onclick = () => tr.dataset.t && D.by[tr.dataset.t] && openTicker(tr.dataset.t));
    $$('.pager button', el).forEach(b => b.onclick = () => { state.page += +b.dataset.p; if (state.page < 0) state.page = 0; draw(); });
  };
  draw();
}

const COL = {
  t: { k: 't', h: 'Symbol', l: 1, cls: 'tk', f: r => esc(r.t) },
  n: { k: 'n', h: 'Name', l: 1, cls: 'nm', f: r => esc(r.n) },
  sec: { k: 'sec', h: 'Sector', l: 1, f: r => `<span class="dim">${esc((r.sec || '').slice(0, 18))}</span>` },
  px: { k: 'px', h: 'Last ₹', f: r => px(r.px) + (r._live ? '<span class="livetag" title="live NSE price">LIVE</span>' : '') },
  c1: { k: 'c1', h: '1D', bg: r => heatBg(r.c1, 0.05), f: r => `<span class="${cls(r.c1)}">${pct(r.c1)}</span>` },
  c5: { k: 'c5', h: '5D', bg: r => heatBg(r.c5, 0.12), f: r => `<span class="${cls(r.c5)}">${pct(r.c5)}</span>` },
  r63: { k: 'r63', h: '3M', bg: r => heatBg(r.r63, 0.5), f: r => `<span class="${cls(r.r63)}">${pct(r.r63, 0)}</span>` },
  rs63: { k: 'rs63', h: 'RS 3M', tip: '63-session return minus Nifty 500', f: r => `<span class="${cls(r.rs63)}">${pct(r.rs63, 0)}</span>` },
  rvol: { k: 'rvol', h: 'RVOL', tip: 'Volume vs 50-day average (projected for the full session when live)', f: r => `<span class="${r.rvol >= 2 ? 'amb' : ''}">${f2(r.rvol, 1)}</span>` },
  tv: { k: 'tv', h: 'Turnover', tip: 'Average daily traded value, last 20 sessions', f: r => crore(r.tv) },
  acc: { k: 'acc', h: 'Accum', tip: 'Estimated accumulation score 0-100', f: r => accBar(r.acc) },
  accd: { k: 'acc_d5', h: 'Δ5d', f: r => `<span class="${cls(r.acc_d5)}">${isN(r.acc_d5) ? (r.acc_d5 > 0 ? '+' : '') + r.acc_d5.toFixed(0) : '—'}</span>` },
  dist: { k: 'dist', h: 'Distr', tip: 'Distribution score 0-100', f: r => distBar(r.dist) },
  flow: { k: 'flow', h: 'Flow', tip: 'Smart-money flow score 0-100: delivery %, institutional bulk/block deals, promoter & insider trades, SAST, promoter holding/pledge, F&O OI buildup, absorption volume', f: r => flowBar(r.flow) },
  dp: { k: 'dp', h: 'Deliv %', tip: 'Delivery % today; ↑ = 5-day delivery ≥ 1.3× its 20-day average', f: r => isN(r.dp) ? `${f2(r.dp, 0)}%${isN(r.dpr) && r.dpr >= 1.3 ? ' <span class="pos">↑' + f2(r.dpr, 1) + '×</span>' : ''}` : '<span class="dim">—</span>' },
  oib: { k: 'oib', h: 'F&amp;O OI', l: 1, tip: 'Stock futures OI buildup over 5 sessions', f: r => r.oib ? `<span class="${/Long build|Short cov/.test(r.oib) ? 'pos' : 'neg'}">${esc(r.oib)}</span>` : '<span class="dim">—</span>' },
  prom: { k: 'promc', h: 'Promoter Δ', tip: 'Promoter holding change vs previous quarter (pp)', f: r => isN(r.promc) ? `<span class="${cls(r.promc)}">${r.promc > 0 ? '+' : ''}${f2(r.promc, 2)}</span>` : '<span class="dim">—</span>' },
  pled: { k: 'pled', h: 'Pledge %', tip: 'Pledged share of promoter holding', f: r => isN(r.pled) ? `<span class="${r.pled >= 20 ? 'neg' : r.pled >= 5 ? 'amb' : ''}">${f2(r.pled, 1)}</span>` : '<span class="dim">—</span>' },
  ph: { k: 'ph', h: 'Phase', l: 1, f: r => phb(r.ph) },
  dec: { k: 'dec', h: 'Decision', l: 1, f: r => badge(r.dec), sv: r => -DEC_ORDER.indexOf(r.dec) },
  rr: { k: 'rr', h: 'Up/ML-Dn', tip: 'Expected upside to T1 ÷ ML-expected 60-session max drawdown (≥2 required for ACCUMULATE). No stop losses are used.', f: r => rrf(r.rr) },
  rrz: { k: 'rrz', h: 'Up/Dn zone', tip: 'Same ratio if filled in the accumulation zone', f: r => rrf(r.rrz) },
  pdd: { k: 'pd10_60', h: 'Downside P', tip: 'Calibrated ML probability of trading ≥10% below today\'s close within 60 sessions', f: r => pdc(r.pd10_60) },
  pdd20: { k: 'pd10_20', h: 'P↓10% 20d', tip: 'ML probability of a ≥10% drawdown within 20 sessions', f: r => pdc(r.pd10_20) },
  edd: { k: 'edd', h: 'ML exp DD', tip: 'ML-expected max drawdown over the next 60 sessions', f: r => isN(r.edd) ? `<span class="neg">-${(r.edd * 100).toFixed(1)}%</span>` : '<span class="dim">—</span>' },
  pu60: { k: 'pu60', h: 'P↑ top10% 60d', tip: 'ML probability that the 60-session return ranks in the top decile of NSE stocks (base rate 10%)', f: r => isN(r.pu60) ? `<span class="${r.pu60 >= 0.2 ? 'pos' : r.pu60 >= 0.12 ? 'amb' : 'dim'}">${(r.pu60 * 100).toFixed(0)}%</span>` : '<span class="dim">—</span>' },
  gates: { k: 'gates_ok', h: 'Gates', l: 1, tip: 'Early-tier starter gates: ML 20d downside, upside/ML-downside ≥2, no distribution, regime not risk-off, promoter pledge < 20%', sv: r => r.gates_ok === true ? 2 : r.gates_ok === false ? 0 : 1,
    f: r => r.gates_ok === true ? '<span class="chip g">PASS</span>' : r.gates_ok === false ? `<span class="chip r" title="${esc((r.gates_fail || []).join(' · '))}">FAIL${(r.gates_fail || []).length ? ' ' + r.gates_fail.length : ''}</span>` : '<span class="dim">—</span>' },
  size: { k: 'size', h: 'Size', tip: 'Tranche size multiplier (scaled inversely to ML 20d downside probability)', f: r => isN(r.size) ? f2(r.size, 2) + '×' : '<span class="dim">—</span>' },
  sp: { k: 'sp', h: '40D', tip: '40-session closing-price sparkline', sv: r => r.r63, f: r => miniSpark(r.sp) },
  exr: { k: 'exr', h: 'Exit risk', tip: 'EXIT when ML P(≥10% drop in 20d) crosses the tuned trigger, jumps sharply in 5 sessions, or distribution fires; WATCH at 80% of trigger', sv: r => (r.exb === 'EXIT' ? 10 : 0) + (r.exr || 0),
    bg: r => r.exb === 'EXIT' ? 'rgba(255,77,94,.13)' : r.exb === 'WATCH' ? 'rgba(245,166,35,.10)' : '',
    f: r => `${isN(r.exr) ? `<span class="${r.exr >= 1 ? 'neg' : r.exr >= 0.8 ? 'amb' : 'dim'}">${(r.exr * 100).toFixed(0)}</span>` : '<span class="dim">—</span>'}${r.exb ? ` <span class="xb ${r.exb === 'EXIT' ? 'x-exit' : 'x-watch'}">${r.exb}</span>` : ''}` },
  tier: { k: 'tier', h: 'Tier', l: 1, f: r => r.tier ? `<span class="chip ${r.tier === 'EARLY' ? 'a' : 'g'}">${r.tier}</span>` : '<span class="dim">—</span>' },
  early: { k: 'early', h: 'Early evidence', l: 1, sv: r => (r.early || []).length, f: r => (r.early || []).map(x => `<span class="chip a">${esc(x.replace(/_/g, ' ').toLowerCase())}</span>`).join('') || '<span class="dim">—</span>' },
  lead: { k: 'lead', h: 'Leader setups', l: 1, sv: r => (r.lead || []).length, f: r => (r.lead || []).map(x => `<span class="chip g">${esc(x.replace(/_/g, ' ').toLowerCase())}</span>`).join('') || '<span class="dim">—</span>' },
  zone: { k: 'zl', h: 'Acc. zone', f: r => `<span class="pos">${px(r.zl)}–${px(r.zh)}</span>` },
  t1: { k: 't1', h: 'T1', f: r => `<span class="hi">${px(r.t1)}</span>` },
  t2: { k: 't2', h: 'T2', f: r => px(r.t2) },
  score: { k: 'score', h: 'Rank', tip: 'Composite: 60% accumulation + 25% smart-money flow + upside/ML-downside bonus + ML upside − downside-probability and distribution penalties', f: r => `<span class="amb">${f2(r.score, 0)}</span>` },
  ext: { k: 'ext', h: 'vs 50D', f: r => `<span class="${cls(r.ext)}">${pct(r.ext, 0)}</span>` },
  rsi: { k: 'rsi', h: 'RSI', f: r => `<span class="${r.rsi > 75 ? 'neg' : r.rsi < 30 ? 'pos' : ''}">${f2(r.rsi, 0)}</span>` },
};
const cols = (...ks) => ks.map(k => COL[k]);

// ---------- mini charts ----------
function spark(vals, w = 130, h = 26) {
  const v = (vals || []).filter(isN); if (v.length < 2) return '';
  const mn = Math.min(...v), mx = Math.max(...v), r = mx - mn || 1;
  const pts = v.map((x, i) => `${(i / (v.length - 1) * w).toFixed(1)},${(h - (x - mn) / r * (h - 2) - 1).toFixed(1)}`).join(' ');
  return `<svg width="100%" height="${h}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><polyline fill="none" stroke="${v[v.length - 1] >= v[0] ? '#1fd17a' : '#ff4d5e'}" stroke-width="1.3" points="${pts}"/></svg>`;
}
function miniSpark(v, w = 64, h = 16) {
  if (!v || !v.length) return '<span class="dim">—</span>';
  const pts = v.map((y, i) => y === null ? null : [(i / (v.length - 1)) * w, h - 1 - (y / 99) * (h - 2)]).filter(Boolean);
  if (pts.length < 2) return '<span class="dim">—</span>';
  const up = v[v.length - 1] >= v.find(x => x !== null);
  return `<svg class="msp" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline fill="none" stroke="${up ? '#1fd17a' : '#ff4d5e'}" stroke-width="1.2" points="${pts.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ')}"/></svg>`;
}
const LWC = window.LightweightCharts;
function lwChart(el, h) {
  return LWC.createChart(el, { height: h || el.clientHeight || 220, layout: { background: { type: 'solid', color: '#0f141b' }, textColor: '#7d8a99', fontFamily: '"JetBrains Mono",ui-monospace,Menlo,monospace', fontSize: 10 },
    grid: { vertLines: { color: '#151c25' }, horzLines: { color: '#151c25' } }, rightPriceScale: { borderColor: '#1d2632' }, timeScale: { borderColor: '#1d2632' },
    crosshair: { mode: 0 }, autoSize: true });
}
function heatColor(v, scale) {
  const x = Math.max(-1, Math.min(1, (v || 0) / scale));
  if (x >= 0) return `rgb(${Math.round(20 + 10 * (1 - x))},${Math.round(40 + 120 * x)},${Math.round(40 + 50 * x)})`;
  return `rgb(${Math.round(40 + 160 * -x)},${Math.round(30 + 10 * (1 + x))},${Math.round(40 + 10 * (1 + x))})`;
}
function heatBg(v, scale) {
  if (!isN(v)) return '';
  const x = Math.max(-1, Math.min(1, v / scale)); const a = (Math.abs(x) * 0.32).toFixed(3);
  return x >= 0 ? `rgba(31,209,122,${a})` : `rgba(255,77,94,${a})`;
}

// ---------- tape ----------
const IDX_SHORT = { '^NSEI': 'NIFTY', '^NSEBANK': 'BANKNIFTY', '^CRSLDX': 'NIFTY500', '^CNXSC': 'SMALLCAP100', '^CNXIT': 'NIFTYIT', '^INDIAVIX': 'INDIAVIX', '^NSMIDCP': 'NIFTYNXT50', 'NIFTY_MIDCAP_100.NS': 'MIDCAP100',
  '^CNXAUTO': 'AUTO', '^CNXFMCG': 'FMCG', '^CNXPHARMA': 'PHARMA', '^CNXMETAL': 'METAL', '^CNXREALTY': 'REALTY', '^CNXENERGY': 'ENERGY', '^CNXPSUBANK': 'PSUBANK' };
function tapeItem(x) { return `<span class="ti"${x.t ? ` data-t="${esc(x.t)}"` : ''} data-q="${esc(x.sym)}"><b class="${x.t ? 'amb' : ''}">${esc(x.label)}</b> <span class="tpx">${x.pxs}</span> <span class="tch ${cls(x.chg)}">${pct(x.chg)}</span>${x.extra || ''}</span>`; }
function renderTape() {
  const el = $('#tape'); if (!el || !D.regime) return;
  const items = [];
  Object.entries(D.regime.indices || {}).forEach(([s, x]) => items.push(tapeItem({ sym: s, label: IDX_SHORT[s] || s.replace('^', ''), pxs: px(x.last), chg: x.d1 })));
  const fd = D.regime.fii_dii || []; const lf = fd[fd.length - 1];
  if (lf) items.push(`<span class="ti"><b style="color:var(--saffron)">FII</b> ${crNet(lf.FII)} <b style="color:var(--saffron);margin-left:8px">DII</b> ${crNet(lf.DII)}</span>`);
  D.rows.filter(x => isN(x.c1) && x.tv >= 5e9).sort((a, b) => Math.abs(b.c1) - Math.abs(a.c1)).slice(0, 20)
    .forEach(x => items.push(tapeItem({ sym: x.t, label: x.t, t: x.t, pxs: px(x.px), chg: x.c1, extra: x.exb === 'EXIT' ? ' <span class="xb x-exit">EXIT</span>' : '' })));
  D.rows.filter(x => x.flow >= 30).sort((a, b) => b.flow - a.flow).slice(0, 10)
    .forEach(x => items.push(`<span class="ti" data-t="${esc(x.t)}"><b style="color:var(--saffron)">FLOW ${esc(x.t)}</b> ${f2(x.flow, 0)}${x.dpr >= 1.3 ? ' · delivery ↑' : ''}${x.ibuy ? ' · inst. deal' : ''}</span>`));
  const html = items.join('<i class="sep">|</i>');
  el.innerHTML = `<div class="tape-in">${html}<i class="sep">|</i>${html}</div>`;
  $$('.ti[data-t]', el).forEach(x => x.onclick = () => openTicker(x.dataset.t));
}
function updateTape() {
  const el = $('#tape'); if (!el || !el.firstChild) return renderTape();
  $$('.ti[data-q]', el).forEach(n => {
    const s = n.dataset.q; const ix = (D.regime.indices || {})[s]; const row = D.by[s];
    const last = ix ? ix.last : row?.px, chg = ix ? ix.d1 : row?.c1; if (!isN(last)) return;
    n.querySelector('.tpx').textContent = px(last); const c = n.querySelector('.tch'); c.textContent = pct(chg); c.className = 'tch ' + cls(chg);
  });
}

// ---------- OVERVIEW ----------
let heatMetric = 'net';
function renderOverview() {
  const el = $('#tab-overview'), r = D.regime;
  const opp = D.rows.filter(x => ['STRONG ACCUMULATE', 'ACCUMULATE', 'WAIT FOR BETTER ENTRY'].includes(x.dec)).sort((a, b) => b.score - a.score).slice(0, 20);
  const distw = D.rows.filter(x => x.ph <= 1 || ['PARTIAL PROFIT BOOKING', 'SELL / EXIT'].includes(x.dec)).sort((a, b) => b.dist - a.dist).slice(0, 14);
  const holds = D.rows.filter(x => x.dec === 'HOLD / DO NOT SELL YET').sort((a, b) => b.score - a.score).slice(0, 12);
  const regCol = { 'Risk-on': 'var(--green)', 'Bullish trend': 'var(--green)', 'Sideways / choppy': 'var(--amber)' }[r.label] || 'var(--red)';
  el.innerHTML = `
  <div class="grid g2">
    <div class="panel"><div class="ph"><h3>Top opportunities</h3><span class="sub">ranked by composite · upside vs ML-expected downside ≥ 2:1 prioritised over momentum</span></div><div class="pb tight" id="ov-opp"></div>
      <div class="note">Accumulation signals are estimates. ${D.regime.gate_ok ? 'Accumulation gate is open.' : 'Accumulation gate is closed: ACCUMULATE calls are held back until the Nifty 500 trend and breadth recover; names that qualify show as WAIT.'}</div></div>
    <div class="grid" style="align-content:start">
      <div class="panel"><div class="ph"><h3>Market regime</h3><span class="sub">${esc(D.meta.asof_bar)}</span></div>
        <div class="regime"><div class="lab" style="color:${regCol}">${esc(r.label.toUpperCase())}</div><ul>${(r.why || []).map(w => `<li>${esc(w)}</li>`).join('')}</ul></div>
        <div class="idx">${Object.entries(r.indices || {}).filter(([s]) => ['^NSEI', '^NSEBANK', '^CRSLDX', 'NIFTY_MIDCAP_100.NS', '^CNXSC', '^CNXIT', '^INDIAVIX', '^NSMIDCP', '^CNXPSUBANK'].includes(s)).map(([s, x]) => `<div class="c"><div class="n">${esc(x.name)}</div><div class="p">${px(x.last)} <span class="${cls(s === '^INDIAVIX' ? -x.d1 : x.d1)} small">${pct(x.d1)}</span></div><div class="small dim">1M <span class="${cls(x.d21)}">${pct(x.d21)}</span> · 3M <span class="${cls(x.d63)}">${pct(x.d63)}</span></div>${spark(x.spark)}</div>`).join('')}</div></div>
      <div class="panel"><div class="ph"><h3>Live alerts</h3><span class="sub">Cloudflare cron · every minute in session</span></div><div class="pb tight" id="ov-al" style="max-height:300px;overflow:auto"></div></div>
    </div>
  </div>
  <div class="grid g2" style="margin-top:12px">
    <div class="panel"><div class="ph"><h3>Sector rotation heatmap</h3><span class="sub"><select id="hm-metric" class="btn" aria-label="Heatmap metric"><option value="net">Acc − Dist (avg)</option><option value="c5_med">5D median return</option><option value="r63_med">3M median return</option><option value="pct_acc">% in accumulation</option><option value="pct_dist">% distribution/markdown</option><option value="above50">% above 50DMA</option><option value="flow_avg">Flow score avg</option><option value="deliv_med">Median delivery %</option></select></span></div><div class="pb"><div class="heat" id="heat"></div></div></div>
    <div class="panel"><div class="ph"><h3>Breadth &amp; signal counts</h3><span class="sub">liquid NSE universe, 1y</span></div><div class="pb"><div class="chart" id="ch-breadth"></div><div class="chart" id="ch-accdist" style="height:150px;margin-top:8px"></div></div></div>
  </div>
  <div class="grid g2" style="margin-top:12px">
    <div class="panel"><div class="ph"><h3>Distribution &amp; exit warnings</h3><span class="sub">highest distribution scores</span></div><div class="pb tight" id="ov-dist"></div></div>
    <div class="panel"><div class="ph"><h3>Institutional flows</h3><span class="sub">FII / DII cash (₹ cr) · participant OI · PCR</span></div><div id="ov-fii"></div></div>
  </div>
  <div class="panel" style="margin-top:12px"><div class="ph"><h3>Do not sell yet</h3><span class="sub">uptrends with intact thesis &amp; upside to T1</span></div><div class="pb tight" id="ov-hold"></div></div>`;
  table($('#ov-opp'), cols('t', 'n', 'sp', 'px', 'c1', 'c5', 'acc', 'flow', 'dp', 'ph', 'dec', 'tier', 'pdd20', 'exr', 'pu60', 'rr', 'zone', 't1', 'oib', 'lead'), opp, { maxh: 600, empty: 'No accumulate or wait candidates today.' });
  table($('#ov-dist'), cols('t', 'sp', 'px', 'c5', 'r63', 'dist', 'ph', 'dec', 'exr', 'oib', 'ext', 'rsi'), distw, { maxh: 380 });
  table($('#ov-hold'), cols('t', 'n', 'sp', 'px', 'r63', 'acc', 'dist', 'flow', 'dec', 'exr', 't1', 'pdd', 'edd'), holds, { maxh: 380 });
  $('#ov-fii').innerHTML = fiiBlock(true);
  drawOvAlerts();
  $('#hm-metric').value = heatMetric; $('#hm-metric').onchange = e => { heatMetric = e.target.value; drawHeat(); };
  drawHeat();
  const b = r.breadth.series || [];
  const ch = lwChart($('#ch-breadth'), 220);
  const s1 = ch.addLineSeries({ color: '#3fa9f5', lineWidth: 1.5, title: '% >50DMA' }); const s2 = ch.addLineSeries({ color: '#f5a623', lineWidth: 1.5, title: '% >200DMA' });
  s1.setData(b.map(x => ({ time: x[0], value: x[1] * 100 }))); s2.setData(b.filter(x => isN(x[2])).map(x => ({ time: x[0], value: x[2] * 100 }))); ch.timeScale().fitContent();
  const c2 = lwChart($('#ch-accdist'), 150);
  const a1 = c2.addHistogramSeries({ color: 'rgba(31,209,122,.7)', title: 'acc phases' }); const a2 = c2.addHistogramSeries({ color: 'rgba(255,77,94,.55)', title: 'dist/markdown' });
  a2.setData((r.acc_dist_series || []).map(x => ({ time: x[0], value: x[2] }))); a1.setData((r.acc_dist_series || []).map(x => ({ time: x[0], value: x[1] }))); c2.timeScale().fitContent();
}
function drawOvAlerts() {
  const el = $('#ov-al'); if (!el) return;
  const a = (D.alerts || []).slice(0, 25);
  el.innerHTML = a.length ? feedHtml(a) : `<div class="note" style="border:0">${D.live && D.live.phase === 'open' ? 'No alerts yet today — the monitor checks the watchlist every minute.' : 'No alerts in the last 36h. During NSE hours (9:15–15:30 IST) every zone entry, breakout, volume spike, support break and exit trigger lands here — whether or not the dashboard is open.'}</div>`;
  bindFeed(el);
}
function drawHeat() {
  const m = heatMetric;
  const val = s => m === 'net' ? s.acc_avg - s.dist_avg : s[m];
  const scale = { net: 12, c5_med: 0.04, r63_med: 0.15, pct_acc: 0.05, pct_dist: 0.5, above50: 0.5, flow_avg: 15, deliv_med: 20 }[m];
  const center = { pct_dist: 0.3, above50: 0.5, pct_acc: 0.01, flow_avg: 6, deliv_med: 45 }[m] || 0;
  const sign = m === 'pct_dist' ? -1 : 1;
  const fmt = v => ['c5_med', 'r63_med', 'pct_acc', 'pct_dist', 'above50'].includes(m) ? pct(v, 1, m.endsWith('_med')) : m === 'deliv_med' ? f2(v, 0) + '%' : f2(v, 1);
  $('#heat').innerHTML = (D.sectors || []).filter(s => s.n >= 3 && isN(val(s))).sort((a, b) => val(b) - val(a)).map(s => `<div class="cell" data-s="${esc(s.sector)}" style="background:${heatColor(sign * (val(s) - center), scale)}"><div class="s">${esc(s.sector)}</div><div class="v">${fmt(val(s))}</div><div class="m">${s.n} names · acc ${f2(s.acc_avg, 0)} / dist ${f2(s.dist_avg, 0)} · ${s.n_acc || 0} accumulate</div></div>`).join('') || '<div class="dim small">No sector data.</div>';
  $$('#heat .cell').forEach(c => c.onclick = () => { scanState.sec = c.dataset.s; rendered.scanner = false; showTab('scanner'); });
}
function fiiBlock(compact) {
  const r = D.regime || {}; const fd = (r.fii_dii || []).slice(-10); const poi = r.participant_oi || {}; const io = r.index_oi || {};
  if (!fd.length && !poi.FII && !io.NIFTY) return '<div class="note" style="border:0">FII/DII, participant OI and PCR arrive with the evening scan (NSE publishes them after the close).</div>';
  const mx = Math.max(1, ...fd.flatMap(x => [Math.abs(x.FII || 0), Math.abs(x.DII || 0)]));
  const bar = (lab, v) => `<span class="dim">${esc(lab)}</span><div class="fb"><i style="left:${v >= 0 ? 50 : 50 - Math.abs(v) / mx * 50}%;width:${Math.abs(v) / mx * 50}%;background:${v >= 0 ? 'var(--green)' : 'var(--red)'}"></i></div><span style="text-align:right">${crNet(v)}</span>`;
  const last = fd[fd.length - 1] || {}; const s5 = k => fd.slice(-5).reduce((s, x) => s + (x[k] || 0), 0);
  const mx5 = Math.max(mx, Math.abs(s5('FII')), Math.abs(s5('DII')));
  const bar5 = (lab, v) => `<span class="dim">${esc(lab)}</span><div class="fb"><i style="left:${v >= 0 ? 50 : 50 - Math.abs(v) / mx5 * 50}%;width:${Math.abs(v) / mx5 * 50}%;background:${v >= 0 ? 'var(--green)' : 'var(--red)'}"></i></div><span style="text-align:right">${crNet(v)}</span>`;
  let h = `<div class="fbars">${last.date ? bar('FII ' + last.date.slice(5), last.FII) + bar('DII ' + last.date.slice(5), last.DII) : ''}${fd.length >= 3 ? bar5(`FII ${Math.min(5, fd.length)}d`, s5('FII')) + bar5(`DII ${Math.min(5, fd.length)}d`, s5('DII')) : ''}</div>`;
  if (!compact && fd.length >= 3) {
    h += `<div class="vbars">${fd.map(x => `<div class="c" title="${esc(x.date)} FII ${int(x.FII)} / DII ${int(x.DII)} cr"><div style="display:flex;gap:1px;height:100%">${['FII', 'DII'].map(k => { const v = x[k] || 0, hgt = Math.abs(v) / mx * 50; return `<i style="height:${hgt}%;margin-top:${v >= 0 ? 50 - hgt : 50}%;background:${k === 'FII' ? 'var(--saffron)' : 'var(--blue)'};flex:1"></i>`; }).join('')}</div></div>`).join('')}</div><div class="legend"><b style="background:var(--saffron)"></b>FII <b style="background:var(--blue)"></b>DII · daily net, ${esc(fd[0].date)} → ${esc(fd[fd.length - 1].date)}</div>`;
  }
  h += `<div class="kv">${['FII', 'DII', 'PRO', 'CLIENT'].filter(k => poi[k]).map(k => `<div><div class="k">${{ FII: 'FII', DII: 'DII', PRO: 'Prop', CLIENT: 'Retail' }[k]} index fut long</div><div class="v ${poi[k].idx_fut_long_pct >= 0.5 ? 'pos' : 'neg'}">${pct(poi[k].idx_fut_long_pct, 0, false)} <span class="small dim">${isN(poi[k].idx_fut_long_pct_5d_ago) ? '5d ' + pct(poi[k].idx_fut_long_pct - poi[k].idx_fut_long_pct_5d_ago, 0) : ''}</span></div></div>`).join('')}
    ${['NIFTY', 'BANKNIFTY'].filter(k => io[k]).map(k => `<div><div class="k">${k} PCR (OI)</div><div class="v">${f2(io[k].pcr, 2)} <span class="small dim">${esc(io[k].buildup || '')}</span></div></div>`).join('')}</div>`;
  return h;
}

// ---------- SCANNER ----------
const scanState = { q: '', dec: '', ph: '', sec: '', sz: '', minAcc: 0, minRR: 0, minFlow: 0, fno: false, sl: false };
function renderScanner() {
  const el = $('#tab-scanner');
  const secs = [...new Set(D.rows.map(r => r.sec))].sort();
  el.innerHTML = `<div class="panel"><div class="ph"><h3>NSE stock scanner</h3><span class="sub">${int(D.rows.length)} liquid NSE stocks · click a row for the full research panel</span></div>
  <div class="filters">
    <label>Search<input id="f-q" value="${esc(scanState.q)}" placeholder="symbol / name"></label>
    <label>Decision<select id="f-dec"><option value="">All</option>${DEC_ORDER.map(d => `<option ${scanState.dec === d ? 'selected' : ''}>${d}</option>`).join('')}</select></label>
    <label>Phase<select id="f-ph"><option value="">All</option>${Object.entries(PH).map(([k, v]) => `<option value="${k}" ${scanState.ph === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
    <label>Sector<select id="f-sec"><option value="">All</option>${secs.map(s => `<option ${scanState.sec === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select></label>
    <label>Size<select id="f-sz"><option value="">All</option>${['Large', 'Mid', 'Small', 'Micro', 'Unlisted in indices'].map(s => `<option value="${s}" ${scanState.sz === s ? 'selected' : ''}>${s === 'Unlisted in indices' ? 'Other' : s}</option>`).join('')}</select></label>
    <label>Min accum<input id="f-acc" type="number" value="${scanState.minAcc}" style="width:70px"></label>
    <label>Min Up/Dn<input id="f-rr" type="number" step="0.5" value="${scanState.minRR}" style="width:70px"></label>
    <label>Min flow<input id="f-fl" type="number" value="${scanState.minFlow}" style="width:70px"></label>
    <label class="chk"><input id="f-fno" type="checkbox" ${scanState.fno ? 'checked' : ''}> F&amp;O only</label>
    <label class="chk"><input id="f-sl" type="checkbox" ${scanState.sl ? 'checked' : ''}> Deep-researched only</label>
    <button class="btn" id="f-reset">Reset</button><button class="btn" id="f-csv">CSV</button>
  </div><div id="scan-tbl"></div></div>`;
  const upd = () => { Object.assign(scanState, { q: $('#f-q').value.trim().toLowerCase(), dec: $('#f-dec').value, ph: $('#f-ph').value, sec: $('#f-sec').value, sz: $('#f-sz').value,
    minAcc: +$('#f-acc').value || 0, minRR: +$('#f-rr').value || 0, minFlow: +$('#f-fl').value || 0, fno: $('#f-fno').checked, sl: $('#f-sl').checked }); drawScan(); };
  $$('.filters input,.filters select', el).forEach(i => i.oninput = upd);
  $('#f-reset').onclick = () => { Object.assign(scanState, { q: '', dec: '', ph: '', sec: '', sz: '', minAcc: 0, minRR: 0, minFlow: 0, fno: false, sl: false }); renderScanner(); };
  $('#f-csv').onclick = () => {
    const ks = ['t', 'n', 'sec', 'sz', 'px', 'c1', 'c5', 'acc', 'dist', 'flow', 'dp', 'oib', 'ph', 'dec', 'rr', 'zl', 'zh', 'bo', 't1', 't2', 'pd10_20', 'pd10_60', 'edd', 'score'];
    const csv = [ks.join(',')].concat(filtered().map(r => ks.map(k => JSON.stringify(k === 'ph' ? PH[r.ph] : (r[k] ?? ''))).join(','))).join('\n');
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' })); a.download = `smi-india-scan-${D.meta.asof_bar}.csv`; a.click();
  };
  drawScan();
}
function filtered() {
  const s = scanState;
  return D.rows.filter(r => (!s.q || r.t.toLowerCase().includes(s.q) || (r.n || '').toLowerCase().includes(s.q)) && (!s.dec || r.dec === s.dec) && (s.ph === '' || String(r.ph) === s.ph)
    && (!s.sec || r.sec === s.sec) && (!s.sz || r.sz === s.sz) && (r.acc || 0) >= s.minAcc && (!s.minRR || (r.rr || 0) >= s.minRR) && (r.flow || 0) >= s.minFlow && (!s.fno || r.fno) && (!s.sl || r.sl));
}
function drawScan() {
  const el = $('#scan-tbl'); el._st = el._st || { key: 'score', dir: -1, page: 0 }; el._st.page = 0;
  table(el, cols('t', 'n', 'sec', 'px', 'c1', 'c5', 'r63', 'rs63', 'rvol', 'tv', 'acc', 'accd', 'dist', 'flow', 'dp', 'oib', 'ph', 'dec', 'rr', 'rrz', 'zone', 'pdd', 'edd', 'pu60', 't1', 'score'), filtered(), { per: 100, sort: 'score' });
}

// ---------- LIVE ALERTS ----------
const alState = { sev: '', kind: '', mine: false };
const KIND_HELP = [['Entered accumulate zone', 'price traded inside the scanner\'s accumulate zone (ACCUMULATE / WAIT / early names)'], ['Breakout', 'crossed the breakout level on ≥1.5× projected volume'],
  ['Hit target 1', 'ACCUMULATE name reached T1'], ['Broke support', 'fell below 40-day support'], ['Volume spike', 'projected volume ≥3× the 50-day average with a ≥2% move'],
  ['Exit trigger', 'stock flagged EXIT by the risk model fell ≥3%'], ['Sharp drop', 'accumulate / wait name down ≥5%'], ['Nifty up / down sharply', 'Nifty 50 moved ≥1.5%'], ['Volatility spike', 'India VIX up ≥10%']];
function feedHtml(a) {
  return `<ul class="feed">${a.map(x => `<li class="s${x.sev}" data-t="${esc(sym(x.t))}"><time>${istTime(x.ts)}</time><span class="tk">${esc(sym(x.t))}</span><span class="k">${esc(x.kind)}</span><span class="m">${esc(x.msg)}</span></li>`).join('')}</ul>`;
}
function bindFeed(el) { $$('.feed li', el).forEach(li => li.onclick = () => { if (D.by[li.dataset.t]) openTicker(li.dataset.t); }); }
function renderAlerts() {
  const el = $('#tab-alerts'); const L = D.live; const all = D.alerts || [];
  const W = new Set(loadW().map(w => w.t));
  const kinds = [...new Set(all.map(x => x.kind))].sort();
  const list = all.filter(x => (!alState.sev || String(x.sev) === alState.sev) && (!alState.kind || x.kind === alState.kind) && (!alState.mine || W.has(sym(x.t))));
  const byKind = {}; all.forEach(x => { const k = /^Nifty/.test(x.kind) ? 'Nifty up / down sharply' : x.kind; byKind[k] = (byKind[k] || 0) + 1; });
  const ph = L ? { open: 'NSE session — checking every minute', pre: 'pre-open — every 5 min', post: 'closing session — every 5 min', closed: 'market closed — every 30 min' }[L.phase] : 'monitor not reachable';
  el.innerHTML = `<div class="callout" style="margin-bottom:12px"><span class="livedot ${L && L.phase === 'open' ? 'on' : ''}"></span><b>Always-on monitor</b> — a Cloudflare cron checks ${L ? L.n : 'up to 300'} watchlist names (accumulate, wait, early, exit-risk and top-flow stocks) plus Nifty and India VIX against the scanner's levels, whether or not this page is open. ${esc(ph)}${L ? ` · last check ${istFmt(L.asof)}` : ''}. Each alert fires once per stock per day.</div>
  <div class="grid g2">
    <div class="panel"><div class="ph"><h3>Alert feed</h3><span class="sub">${list.length} of ${all.length} · last 36 hours</span></div>
      <div class="segs" id="al-sev">${[['', 'All'], ['1', 'Entries & breakouts'], ['2', 'Watch'], ['3', 'Risk & exits']].map(([v, l]) => `<button data-v="${v}" class="${alState.sev === v ? 'on' : ''}">${l}</button>`).join('')}
        <select id="al-kind" class="btn" style="margin-left:8px" aria-label="Alert type"><option value="">Every alert type</option>${kinds.map(k => `<option ${alState.kind === k ? 'selected' : ''}>${esc(k)}</option>`).join('')}</select>
        <label class="small dim" style="margin-left:10px;display:flex;align-items:center;gap:5px"><input type="checkbox" id="al-mine" ${alState.mine ? 'checked' : ''}> My watchlist only</label></div>
      <div id="al-feed" style="max-height:720px;overflow:auto">${list.length ? feedHtml(list) : `<div class="note" style="border:0">${all.length ? 'No alerts match these filters.' : 'No alerts in the last 36 hours. They appear here during NSE hours as soon as a rule fires.'}</div>`}</div></div>
    <div class="grid" style="align-content:start">
      <div class="panel"><div class="ph"><h3>What fires an alert</h3><span class="sub">count = last 36h</span></div><div class="pb tight"><table class="t"><tbody>${KIND_HELP.map(([k, v]) => `<tr><td class="l amb">${esc(k)}</td><td class="l dim" style="white-space:normal">${esc(v)}</td><td>${byKind[k] || 0}</td></tr>`).join('')}</tbody></table></div></div>
      <div class="panel"><div class="ph"><h3>Live session</h3></div><div class="pb"><div class="kv">
        <div><div class="k">Phase</div><div class="v">${esc(L ? L.phase : '—')}</div></div><div><div class="k">Last check</div><div class="v small">${L ? istFmt(L.asof) : '—'}</div></div>
        <div><div class="k">Names tracked</div><div class="v">${L ? L.n : '—'}</div></div><div><div class="k">Last NSE print</div><div class="v small">${L && L.newest_trade_utc ? istFmt(L.newest_trade_utc) : '—'}</div></div>
        <div><div class="k">Levels from scan</div><div class="v small">${esc(L ? L.scan_asof : D.meta.asof_bar)}</div></div></div></div></div>
    </div></div>`;
  bindFeed($('#al-feed'));
  $$('#al-sev button').forEach(b => b.onclick = () => { alState.sev = b.dataset.v; renderAlerts(); });
  $('#al-kind').onchange = e => { alState.kind = e.target.value; renderAlerts(); };
  $('#al-mine').onchange = e => { alState.mine = e.target.checked; renderAlerts(); };
}

// ---------- EARLY SIGNALS ----------
function renderEarly() {
  const el = $('#tab-early'); const E = D.early || { groups: [], text: {} }; const T = E.text || {};
  const rows_ = D.rows.filter(r => (r.early || []).length && r.ph !== 0 && r.ph !== 1).sort((a, b) => (b.tier === 'EARLY') - (a.tier === 'EARLY') || (b.score || 0) - (a.score || 0));
  el.innerHTML = `<div class="callout" style="margin-bottom:12px"><b>Early tier</b> — signals designed to fire <i>before</i> confirmation, near the lows: selling climax, Wyckoff spring, volume dry-up, OBV/A-D bullish divergence, RS rising while price is flat, industry-group rotation, plus India live-only evidence (delivery % surging in a flat base, promoter/insider market buying after a &gt;25% drawdown, institutional bulk/block buying, futures long buildup). Early signals fail more often than confirmed ones — the plan is a <b>25% starter</b> with a limit ladder through the zone and adds on confirmation, sized by the ML downside probability.</div>
  <div class="panel"><div class="ph"><h3>Early accumulation candidates</h3><span class="sub">${rows_.length} names with early evidence in the last 10 sessions (distribution/markdown excluded)</span></div><div class="pb tight" id="ea-tbl"></div></div>
  <div class="panel" style="margin-top:12px"><div class="ph"><h3>Industry-group rotation</h3><span class="sub">equal-weight NSE industry RS vs Nifty 500 · turning = 20d RS up while 6-month RS still down</span></div><div class="pb tight" id="ea-grp"></div></div>
  <div class="panel" style="margin-top:12px"><div class="ph"><h3>Pattern glossary</h3></div><div class="pb small">${Object.entries(T).map(([k, v]) => `<div style="margin:3px 0"><b class="amb">${esc(k.replace(/_/g, ' '))}</b> — ${esc(v)}</div>`).join('')}</div></div>`;
  table($('#ea-tbl'), cols('t', 'n', 'sec', 'px', 'c5', 'r63', 'acc', 'flow', 'dp', 'ph', 'dec', 'tier', 'gates', 'size', 'early', 'pdd20', 'pdd', 'pu60', 'rr', 'zone', 't1', 'score'), rows_, { per: 100, maxh: 700 });
  table($('#ea-grp'), [{ k: 'group', h: 'Industry group', l: 1, f: r => `<span class="hi">${esc(r.group)}</span>` }, { k: 'n', h: 'Members', f: r => r.n },
    { k: 'turning', h: 'Turning', l: 1, sv: r => r.turning ? 1 : 0, f: r => r.turning ? `<span class="pos">YES</span> <span class="dim small">${r.days_since_turn ?? 0}d</span>` : '<span class="dim">no</span>' },
    { k: 'rs20', h: 'RS 20d', f: r => `<span class="${cls(r.rs20)}">${pct(r.rs20, 1)}</span>` }, { k: 'rs63', h: 'RS 3M', f: r => `<span class="${cls(r.rs63)}">${pct(r.rs63, 1)}</span>` }, { k: 'rs126', h: 'RS 6M', f: r => `<span class="${cls(r.rs126)}">${pct(r.rs126, 1)}</span>` },
    { k: 'spark', h: 'Group RS (6M)', l: 1, f: r => spark(r.spark, 110, 22) },
    { k: 'near', h: 'Members still near lows', l: 1, f: r => (r.members_near_lows || []).slice(0, 6).map(m => `<a href="#" class="chip" data-o="${esc(sym(m.t))}">${esc(sym(m.t))} +${(m.above_126d_low * 100).toFixed(0)}%</a>`).join('') || '<span class="dim">—</span>' }], E.groups || [], { per: 80, maxh: 640 });
  $$('#ea-grp [data-o]').forEach(a => a.onclick = e => { e.preventDefault(); e.stopPropagation(); openTicker(a.dataset.o); });
}

// ---------- SMART-MONEY FLOW (India's whale tab) ----------
let oiGroup = 'Long buildup';
function renderFlow() {
  const el = $('#tab-flow'); const F = D.flows || {}; const st = F.status || {};
  const top = D.rows.filter(r => r.flow >= 15).sort((a, b) => b.flow - a.flow).slice(0, 150);
  el.innerHTML = `<div class="callout" style="margin-bottom:12px"><b>Smart-money footprints (India)</b> — every item is a <b>real NSE file or SEBI disclosure</b> with its date and delay: delivery % (end of day), bulk &amp; block deals (same evening; HFT / prop-desk same-day churn removed), FII/DII cash flows (provisional, market-wide), participant-wise and stock futures OI, promoter/director market trades (SEBI PIT, within 2 trading days), substantial acquisitions (SAST) and promoter holding &amp; pledge (quarterly). Footprints, not proof of current buying.</div>
  <div class="panel"><div class="ph"><h3>Smart-money flow leaderboard</h3><span class="sub">score 0–100 · feeds 25% of the opportunity rank</span></div><div class="pb tight" id="fl-top"></div></div>
  <div class="grid g2" style="margin-top:12px">
    <div class="panel"><div class="ph"><h3>FII / DII cash flows</h3><span class="sub">NSE provisional · ₹ crore · ${((D.regime || {}).fii_dii || []).length} sessions collected</span></div>${fiiBlock(false)}</div>
    <div class="panel"><div class="ph"><h3>Delivery surges</h3><span class="sub">5-day delivery ≥ 1.3× its 20-day average · NSE sec_bhavdata_full</span></div><div class="pb tight" id="fl-dl"></div></div>
  </div>
  <div class="panel" style="margin-top:12px"><div class="ph"><h3>Bulk &amp; block deals</h3><span class="sub">last 10 sessions · ${esc((st.deals || {}).status || 'n/a')}</span></div><div class="segs" id="fl-inst">${[['1', 'Institutions'], ['0', 'All clients']].map(([v, l], i) => `<button data-v="${v}" class="${i === 0 ? 'on' : ''}">${l}</button>`).join('')}</div><div class="pb tight" id="fl-deals"></div></div>
  <div class="grid g2" style="margin-top:12px">
    <div class="panel"><div class="ph"><h3>Promoter &amp; insider market trades</h3><span class="sub">SEBI PIT · 90 days · ${esc((st.insider || {}).status || 'n/a')}</span></div><div class="pb tight" id="fl-ins"></div></div>
    <div class="panel"><div class="ph"><h3>Substantial acquisitions (SAST)</h3><span class="sub">Regulation 29 · 60 days · ${esc((st.sast || {}).status || 'n/a')}</span></div><div class="pb tight" id="fl-sast"></div></div>
  </div>
  <div class="grid g2" style="margin-top:12px">
    <div class="panel"><div class="ph"><h3>Futures OI buildup</h3><span class="sub">stock futures · 5 sessions · ${esc((st.fo || {}).latest || '')}</span></div><div class="segs" id="fl-oiseg">${['Long buildup', 'Short covering', 'Short buildup', 'Long unwinding'].map(g => `<button data-g="${g}" class="${oiGroup === g ? 'on' : ''}">${g}</button>`).join('')}</div><div class="pb tight" id="fl-oi"></div></div>
    <div class="panel"><div class="ph"><h3>Promoter holding &amp; pledge watch</h3><span class="sub">deep-researched names · quarterly shareholding</span></div><div class="pb tight" id="fl-prom"></div></div>
  </div>`;
  table($('#fl-top'), [COL.t, COL.n, COL.px, COL.c5, COL.flow, COL.acc, COL.dec, { k: 'ev', h: 'Evidence', l: 1, f: r => {
    const e = []; if (isN(r.dpr) && r.dpr >= 1.3) e.push(['g', `delivery ${f2(r.dpr, 1)}×`]); if (r.ibuy) e.push(['g', `${r.ibuy} inst. buyer${r.ibuy > 1 ? 's' : ''}`]); if (r.insb) e.push(['g', `${r.insb} insider buyer${r.insb > 1 ? 's' : ''}`]);
    if (isN(r.promc) && r.promc !== 0) e.push([r.promc > 0 ? 'g' : 'r', `promoter ${r.promc > 0 ? '+' : ''}${f2(r.promc, 2)}pp`]); if (isN(r.pled) && r.pled >= 20) e.push(['r', `pledge ${f2(r.pled, 0)}%`]); if (r.oib) e.push([/Long build|Short cov/.test(r.oib) ? 'g' : 'r', r.oib.toLowerCase()]);
    return `<div class="ev">${e.map(([c, t]) => `<span class="chip ${c}">${esc(t)}</span>`).join('') || '<span class="dim small">absorption / gap volume</span>'}</div>`; } }], top, { sort: 'flow', maxh: 520, empty: 'No stocks with a flow score ≥ 15 yet.' });
  table($('#fl-dl'), cols('t', 'px', 'c5', 'dp', 'flow', 'acc', 'dec'), D.rows.filter(r => isN(r.dpr) && r.dpr >= 1.3).sort((a, b) => b.dpr - a.dpr), { maxh: 420, empty: 'No delivery surges today (or delivery data not available yet).' });
  const deals = inst => table($('#fl-deals'), [{ k: 'date', h: 'Date', l: 1, f: r => esc(r.date) }, { k: 't', h: 'Symbol', l: 1, cls: 'tk', f: r => esc(r.t) }, { k: 'client', h: 'Client', l: 1, f: r => `<span class="${r.inst ? 'hi' : 'dim'}">${esc(r.client)}</span>` },
    { k: 'side', h: 'Side', l: 1, f: r => `<span class="${r.side === 'B' ? 'pos' : 'neg'}">${r.side === 'B' ? 'BUY' : 'SELL'}</span>` }, { k: 'qty', h: 'Qty', f: r => qty(r.qty) }, { k: 'price', h: 'Price ₹', f: r => px(r.price) },
    { k: 'val_cr', h: 'Value', f: r => isN(r.val_cr) ? '₹' + f2(r.val_cr, 1) + ' cr' : '—' }, { k: 'kind', h: 'Type', l: 1, f: r => `<span class="chip ${r.kind === 'block' ? 'a' : ''}">${esc(r.kind)}</span>` }],
    (F.deals || []).filter(r => !inst || r.inst), { sort: 'date', maxh: 460, empty: (st.deals || {}).status === 'failed' ? 'NSE did not return deal data this run; it retries on the next scan.' : 'No institutional bulk or block deals in the last 10 sessions.' });
  deals(true); $$('#fl-inst button').forEach(b => b.onclick = () => { $$('#fl-inst button').forEach(x => x.classList.toggle('on', x === b)); $('#fl-deals')._st = null; deals(b.dataset.v === '1'); });
  table($('#fl-ins'), [{ k: 'date', h: 'Date', l: 1, f: r => esc(r.date || '—') }, { k: 't', h: 'Symbol', l: 1, cls: 'tk', f: r => esc(r.t) }, { k: 'who', h: 'Person', l: 1, f: r => `${esc(r.who)} <span class="dim small">${esc(r.cat)}</span>` },
    { k: 'side', h: 'Side', l: 1, f: r => `<span class="${r.side === 'BUY' ? 'pos' : 'neg'}">${esc(r.side)}</span>` }, { k: 'qty', h: 'Qty', f: r => qty(r.qty) }, { k: 'val_cr', h: 'Value', f: r => isN(r.val_cr) ? '₹' + f2(r.val_cr, 2) + ' cr' : '—' }],
    F.insider || [], { sort: 'date', maxh: 440, empty: (st.insider || {}).status === 'failed' ? 'NSE did not return insider data this run; it retries on the next scan.' : 'No promoter or insider market trades in 90 days.' });
  table($('#fl-sast'), [{ k: 'date', h: 'Date', l: 1, f: r => esc(r.date) }, { k: 't', h: 'Symbol', l: 1, cls: 'tk', f: r => esc(r.t) }, { k: 'acquirer', h: 'Acquirer', l: 1, f: r => esc(r.acquirer) }, { k: 'type', h: 'Type', l: 1, f: r => esc(r.type) },
    { k: 'promoter', h: 'Category', l: 1, f: r => `<span class="dim">${esc(r.promoter)}</span>` }, { k: 'after_pct', h: 'Holding after', f: r => isN(r.after_pct) ? f2(r.after_pct, 2) + '%' : '—' }],
    F.sast || [], { maxh: 440, empty: (st.sast || {}).status === 'failed' ? 'NSE did not return SAST data this run.' : 'No substantial acquisitions in 60 days.' });
  const oi = () => table($('#fl-oi'), [{ k: 't', h: 'Symbol', l: 1, cls: 'tk', f: r => esc(r.t) }, { k: 'oi5', h: 'OI 5d', f: r => `<span class="${cls(r.oi5)}">${pct(r.oi5)}</span>` }, { k: 'px5', h: 'Price 5d', f: r => `<span class="${cls(r.px5)}">${pct(r.px5)}</span>` },
    { k: 'b1', h: 'Today', l: 1, f: r => esc(r.b1 || '—') }, { k: 'pcr', h: 'PCR', f: r => f2(r.pcr, 2) }, { k: 'acc', h: 'Accum', sv: r => D.by[r.t]?.acc, f: r => D.by[r.t] ? accBar(D.by[r.t].acc) : '—' }, { k: 'dec', h: 'Decision', l: 1, f: r => D.by[r.t] ? badge(D.by[r.t].dec) : '—' }],
    (F.oi || []).filter(r => r.b === oiGroup), { sort: 'oi5', maxh: 440, empty: 'No stocks in this bucket.' });
  oi(); $$('#fl-oiseg button').forEach(b => b.onclick = () => { oiGroup = b.dataset.g; $$('#fl-oiseg button').forEach(x => x.classList.toggle('on', x === b)); $('#fl-oi')._st = null; oi(); });
  table($('#fl-prom'), cols('t', 'n', 'px', 'prom', 'pled', 'flow', 'dec'), D.rows.filter(r => isN(r.promc) || isN(r.pled)), { sort: 'promc', maxh: 440, empty: 'Shareholding data not available this run.' });
}

// ---------- HEATMAP (treemap: sector -> stocks, sized by turnover) ----------
let tmMetric = 'c1';
function squarify(items, x, y, w, h) {
  const out = []; const total = items.reduce((a, b) => a + b.v, 0) || 1; let rest = items.slice(); const scale = (w * h) / total;
  while (rest.length) {
    const short = Math.min(w, h); let row = [], best = Infinity;
    for (const it of rest) { const r2 = [...row, it]; const s = r2.reduce((a, b) => a + b.v * scale, 0); const mx = Math.max(...r2.map(z => z.v * scale)), mn = Math.min(...r2.map(z => z.v * scale));
      const worst = Math.max(short * short * mx / (s * s), (s * s) / (short * short * mn)); if (worst > best) break; best = worst; row = r2; }
    const s = row.reduce((a, b) => a + b.v * scale, 0); const th = s / short; let off = 0;
    row.forEach(it => { const len = it.v * scale / th; if (w >= h) out.push({ ...it, x, y: y + off, w: th, h: len }); else out.push({ ...it, x: x + off, y, w: len, h: th }); off += len; });
    if (w >= h) { x += th; w -= th; } else { y += th; h -= th; }
    rest = rest.slice(row.length);
  }
  return out;
}
let tmResize = false;
function renderTreemap() {
  const el = $('#tab-heat');
  el.innerHTML = `<div class="panel"><div class="ph"><h3>Sector / stock heatmap</h3><span class="sub">size = 20-day average turnover · colour = <select id="tm-m" aria-label="Heatmap colour"><option value="c1">1D return</option><option value="c5">5D return</option><option value="r63">3M return</option><option value="acc">Accumulation score</option><option value="dist">Distribution score</option><option value="flow">Flow score</option><option value="dp">Delivery %</option><option value="pd10_20">ML 20d downside P</option><option value="exr">Exit risk</option></select> · click a tile to open it</span></div><div class="pb tight"><div id="tm" class="tm"></div></div></div>`;
  $('#tm-m').value = tmMetric; $('#tm-m').onchange = e => { tmMetric = e.target.value; drawTreemap(); };
  drawTreemap(); if (!tmResize) { tmResize = true; window.addEventListener('resize', () => { if (cur === 'heat') drawTreemap(); }); }
}
function drawTreemap() {
  const host = $('#tm'); const W = host.clientWidth || 1200, H = Math.max(420, Math.min(780, window.innerHeight - 240)); host.style.height = H + 'px';
  const m = tmMetric, sc = { c1: 0.03, c5: 0.08, r63: 0.3, acc: 25, dist: 25, flow: 25, dp: 25, pd10_20: 0.25, exr: 0.6 }[m], ctr = { acc: 50, dist: 40, flow: 15, dp: 45, pd10_20: 0.3, exr: 0.6 }[m] || 0;
  const sign = ['dist', 'pd10_20', 'exr'].includes(m) ? -1 : 1;
  const secs = {}; D.rows.filter(r => isN(r.tv) && r.tv > 0).forEach(r => { (secs[r.sec || 'Other'] ||= []).push(r); });
  const sItems = Object.entries(secs).map(([s, rs_]) => ({ name: s, rs: rs_, v: rs_.reduce((a, r) => a + r.tv, 0) })).sort((a, b) => b.v - a.v);
  let html = '';
  squarify(sItems, 0, 0, W, H).forEach(S => {
    html += `<div class="tm-s" style="left:${S.x}px;top:${S.y}px;width:${S.w}px;height:${S.h}px"><span class="tm-sl">${esc(S.name)}</span></div>`;
    const top = S.rs.slice().sort((a, b) => b.tv - a.tv); const head = top.slice(0, 40), tail = top.slice(40);
    const items = head.map(r => ({ name: r.t, r, v: r.tv }));
    if (tail.length) items.push({ name: `+${tail.length} more`, r: null, rs: tail, v: tail.reduce((a, r) => a + r.tv, 0) });
    squarify(items, S.x + 1, S.y + 14, Math.max(0, S.w - 2), Math.max(0, S.h - 15)).forEach(I => {
      const vals = I.r ? [I.r] : I.rs; const ok = vals.filter(r => isN(r[m])); const val = ok.length ? ok.reduce((a, r) => a + r[m] * r.tv, 0) / ok.reduce((a, r) => a + r.tv, 0) : null;
      const fmt = !isN(val) ? '—' : ['c1', 'c5', 'r63', 'pd10_20'].includes(m) ? pct(val, 1, m !== 'pd10_20') : m === 'dp' ? f2(val, 0) + '%' : f2(m === 'exr' ? val * 100 : val, 0);
      const big = I.w > 46 && I.h > 26;
      html += `<div class="tm-i" ${I.r ? `data-t="${esc(I.r.t)}"` : ''} title="${esc(I.name)} · ${esc(fmt)}${I.r ? ' · ' + esc(I.r.n) : ''}" style="left:${I.x}px;top:${I.y}px;width:${Math.max(0, I.w - 1)}px;height:${Math.max(0, I.h - 1)}px;background:${isN(val) ? heatColor(sign * (val - ctr), sc) : '#1a222c'}">${big ? `<b>${esc(I.name.slice(0, Math.floor(I.w / 6.5)))}</b><span>${esc(fmt)}</span>` : ''}</div>`;
    });
  });
  host.innerHTML = html;
  $$('.tm-i[data-t]', host).forEach(x => x.onclick = () => openTicker(x.dataset.t));
}

// ---------- RISK & EXITS ----------
function histo(vals, bins = 20, lo = 0, hi = 1) { const c = new Array(bins).fill(0); vals.forEach(v => { if (isN(v)) c[Math.min(bins - 1, Math.max(0, Math.floor((v - lo) / (hi - lo) * bins)))]++; }); return c; }
function histSvg(c, h = 150, color = '#f5a623', marks = []) {
  const mx = Math.max(...c, 1);
  return `<div class="hb" style="height:${h}px">${c.map((v, i) => `<i title="${(i / c.length * 100).toFixed(0)}-${((i + 1) / c.length * 100).toFixed(0)}%: ${v}" style="height:${(v / mx * 100).toFixed(1)}%;background:${color};opacity:${(0.4 + 0.6 * i / c.length).toFixed(2)}"></i>`).join('')}
    ${marks.map(m => `<b class="hm" style="left:${(m.x * 100).toFixed(1)}%;border-color:${m.c};color:${m.c}">${esc(m.l)}</b>`).join('')}</div><div class="hx">${[0, 25, 50, 75, 100].map(p => `<span>${p}%</span>`).join('')}</div>`;
}
function renderRisk() {
  const el = $('#tab-risk'); const rows = D.rows; const thr = D.meta.exit_rule?.thr, jump = D.meta.exit_rule?.jump, gthr = D.meta.early_gate_thr;
  const held = rows.filter(r => /HOLD|ACCUM|PROFIT/.test(r.dec || '') && !/^DO NOT/.test(r.dec || ''));
  const alerts = rows.filter(r => r.exb).sort((a, b) => (b.exb === 'EXIT') - (a.exb === 'EXIT') || (b.exr || 0) - (a.exr || 0));
  const bySec = {}; rows.forEach(r => { if (isN(r.pd10_20)) (bySec[r.sec || 'Other'] ||= []).push(r.pd10_20); });
  const secRows = Object.entries(bySec).filter(([, v]) => v.length >= 5).map(([s, v]) => { v.sort((a, b) => a - b); return { sec: s, n: v.length, med: v[Math.floor(v.length / 2)], p90: v[Math.floor(v.length * 0.9)], hi: v.filter(x => x >= (thr || 0.55)).length / v.length }; }).sort((a, b) => b.med - a.med);
  const pledge = rows.filter(r => isN(r.pled) && r.pled >= 20).sort((a, b) => b.pled - a.pled);
  el.innerHTML = `<div class="grid g2">
    <div class="panel"><div class="ph"><h3>Downside-probability distribution</h3><span class="sub">ML P(≥10% drop within 20 sessions) · all ${int(rows.length)} names vs held/accumulate names</span></div><div class="pb">
      <div class="small dim">Universe</div>${histSvg(histo(rows.map(r => r.pd10_20)), 120, '#f5a623', [thr ? { x: thr, c: '#ff4d5e', l: 'EXIT ' + (thr * 100).toFixed(0) + '%' } : null, gthr ? { x: gthr, c: '#1fd17a', l: 'ENTRY GATE ' + (gthr * 100).toFixed(0) + '%' } : null].filter(Boolean))}
      <div class="small dim" style="margin-top:8px">Hold / accumulate decisions (${held.length})</div>${histSvg(histo(held.map(r => r.pd10_20)), 90, '#3fa9f5', thr ? [{ x: thr, c: '#ff4d5e', l: 'EXIT' }] : [])}
    </div></div>
    <div class="panel"><div class="ph"><h3>Exit-risk alerts</h3><span class="sub">${thr ? `rule: P(≥10%/20d) ≥ ${(thr * 100).toFixed(0)}%${jump ? ` or +${(jump * 100).toFixed(0)} pts in 5d` : ''} or distribution` : ''}</span></div><div class="pb tight" id="rk-alerts"></div></div>
  </div>
  <div class="grid g2" style="margin-top:12px">
    <div class="panel"><div class="ph"><h3>Sector risk concentration</h3><span class="sub">median / 90th pct ML downside P · share above exit trigger</span></div><div class="pb tight" id="rk-sec"></div></div>
    <div class="panel"><div class="ph"><h3>Promoter pledge risk</h3><span class="sub">pledged ≥ 20% of promoter holding · blocks early-tier starters</span></div><div class="pb tight" id="rk-pl"></div></div>
  </div>
  <div class="panel" style="margin-top:12px"><div class="ph"><h3>Distribution in F&amp;O names</h3><span class="sub">short buildup or long unwinding with distribution ≥ 35</span></div><div class="pb tight" id="rk-fo"></div></div>`;
  table($('#rk-alerts'), cols('t', 'sp', 'px', 'c5', 'dec', 'exr', 'pdd20', 'dist', 'ph', 'oib'), alerts, { maxh: 360, per: 200 });
  table($('#rk-sec'), [{ k: 'sec', h: 'Sector', l: 1 }, { k: 'n', h: 'Names' }, { k: 'med', h: 'Median P', f: r => pdc(r.med) }, { k: 'p90', h: '90th pct', f: r => pdc(r.p90) }, { k: 'hi', h: '≥ trigger', f: r => pct(r.hi, 0, false) }], secRows, { nofilter: 1 });
  table($('#rk-pl'), cols('t', 'n', 'px', 'pled', 'prom', 'dec', 'pdd'), pledge, { maxh: 360, empty: 'No deep-researched stock has ≥20% of promoter shares pledged (or pledge data not available this run).' });
  table($('#rk-fo'), cols('t', 'px', 'c5', 'oib', 'dist', 'ph', 'dec', 'exr'), rows.filter(r => /Short buildup|Long unwinding/.test(r.oib || '') && r.dist >= 35), { sort: 'dist', maxh: 400, empty: 'No F&O stocks with both negative OI buildup and distribution today.' });
}

// ---------- DISTRIBUTION ----------
function renderDist() {
  const el = $('#tab-dist'); const rs_ = D.rows.filter(r => r.dist >= 35 || ['PARTIAL PROFIT BOOKING', 'SELL / EXIT'].includes(r.dec) || r.ph <= 1);
  el.innerHTML = `<div class="callout red" style="margin-bottom:12px">Distribution ≠ automatic sell. The engine separates <b>institutional distribution</b> (heavy volume without progress, negative money-flow divergence near highs, failed breakouts, high-delivery down days), <b>trend exhaustion</b> (extended &gt;25–30% above 50DMA, RSI &gt; 75) and <b>markdown</b> (below a falling 50DMA under the 200DMA). It never issues SELL only because a stock has risen.</div>
  <div class="panel"><div class="ph"><h3>Distribution &amp; exit radar</h3><span class="sub">${rs_.length} names with distribution ≥ 35 or distribution/markdown phase</span></div><div id="ds-tbl"></div></div>`;
  table($('#ds-tbl'), cols('t', 'n', 'sec', 'px', 'c5', 'r63', 'rs63', 'dist', 'acc', 'ph', 'dec', 'ext', 'rsi', 'oib', 'dp', 'pdd', 'edd', 'tv'), rs_, { per: 100, sort: 'dist' });
}

// ---------- ACCUMULATION RADAR ----------
function renderRadar() {
  const el = $('#tab-radar');
  const pool = D.rows.filter(r => ['STRONG ACCUMULATE', 'ACCUMULATE', 'WAIT FOR BETTER ENTRY'].includes(r.dec) || (r.acc >= 50 && [2, 3, 4].includes(r.ph))).filter(r => r.dist < 55).sort((a, b) => b.score - a.score);
  const top50 = pool.slice(0, 50);
  el.innerHTML = `<div class="panel"><div class="ph"><h3>Top 50 early opportunities</h3><span class="sub">not-yet-extended setups · accumulation + smart-money flow · upside/ML-downside ≥ 2 preferred</span></div><div class="pb tight" id="rd-top"></div>
    <div class="note">Pool: accumulation-phase names (early / late / confirmed) with distribution &lt; 55. ${top50.length < 50 ? `Only ${top50.length} names currently qualify — the engine does not pad the list.` : ''}</div></div>
    <div class="grid g3" style="margin-top:12px">${CATS.map((c, i) => `<div class="panel"><div class="ph"><h3>${esc(c)}</h3><span class="sub" id="rc-n-${i}"></span></div><div class="pb tight" id="rc-${i}"></div></div>`).join('')}</div>`;
  table($('#rd-top'), cols('t', 'n', 'sec', 'px', 'r63', 'acc', 'accd', 'flow', 'dp', 'ph', 'dec', 'rr', 'rrz', 'zone', 'pdd', 'edd', 't1', 't2', 'score'), top50, { maxh: 640 });
  CATS.forEach((c, i) => { const rs_ = pool.filter(r => (r.cat || []).includes(c)).slice(0, 15); $('#rc-n-' + i).textContent = rs_.length + ' names'; table($('#rc-' + i), cols('t', 'px', 'acc', 'flow', 'dec', 'rr'), rs_, { maxh: 360, nofilter: 1, empty: 'None in the pool today.' }); });
}

// ---------- WATCHLIST / PORTFOLIO (device-local) ----------
const WKEY = 'smi.india.portfolio.v1';
const loadW = () => { try { return JSON.parse(localStorage.getItem(WKEY)) || []; } catch { return []; } };
const saveW = w => { try { localStorage.setItem(WKEY, JSON.stringify(w)); } catch { /* storage unavailable */ } };
function toggleWatch(t) { const w = loadW(); const i = w.findIndex(x => x.t === t); if (i >= 0) w.splice(i, 1); else w.push({ t, sh: 0, avg: 0, note: '', added: new Date().toISOString().slice(0, 10) }); saveW(w); return i < 0; }
function renderWatch() {
  const el = $('#tab-watch'); const W = loadW();
  const rows = W.map(w => { const r = D.by[w.t] || { t: w.t, n: '(not in the liquid universe today)' }; const val = isN(r.px) && w.sh ? r.px * w.sh : null; const cost = w.sh && w.avg ? w.sh * w.avg : null;
    const al = [];
    if (isN(r.px)) {
      if (r.zl && r.px >= r.zl && r.px <= r.zh) al.push(['g', 'IN ACCUMULATION ZONE']);
      if (isN(r.pd10_60) && r.pd10_60 >= 0.5) al.push(['r', `HIGH DOWNSIDE PROB ${(r.pd10_60 * 100).toFixed(0)}%`]);
      if (r.ph === 4) al.push(['g', 'EARLY ACC SIGNAL']); if (r.ph === 2) al.push(['g', 'CONFIRMED']);
      if (r.ph === 1 || r.dec === 'PARTIAL PROFIT BOOKING') al.push(['r', 'DISTRIBUTION']);
      if (r.exb === 'EXIT') al.push(['r', 'EXIT RISK']);
      if (r.bo && r.px >= r.bo) al.push(['g', 'ABOVE BREAKOUT']);
      if (isN(r.pled) && r.pled >= 20) al.push(['r', `PLEDGE ${f2(r.pled, 0)}%`]);
      if (isN(r.dpr) && r.dpr >= 1.3) al.push(['a', 'DELIVERY SURGE']);
    }
    const live = (D.alerts || []).filter(x => sym(x.t) === w.t).length;
    if (live) al.push(['a', `${live} LIVE ALERT${live > 1 ? 'S' : ''}`]);
    return { ...r, w, val, cost, pnl: val !== null && cost ? val - cost : null, pnlp: val !== null && cost ? val / cost - 1 : null, al }; });
  const tv = rows.reduce((a, r) => a + (r.val || 0), 0), tc = rows.reduce((a, r) => a + (r.cost || 0), 0);
  const bySec = {}; rows.forEach(r => { if (r.val) bySec[r.sec || '?'] = (bySec[r.sec || '?'] || 0) + r.val; });
  el.innerHTML = `<div class="grid g2"><div class="panel"><div class="ph"><h3>Watchlist &amp; positions</h3><span class="sub">stored on this device only</span></div>
    <div class="filters"><label>Symbol<input id="w-t" placeholder="e.g. RELIANCE" style="width:110px"></label><label>Shares<input id="w-sh" type="number" style="width:90px"></label><label>Avg price ₹<input id="w-avg" type="number" step="0.05" style="width:100px"></label><label>Thesis / note<input id="w-note" style="width:200px"></label><button class="btn pri" id="w-add">Add / update</button></div>
    <div id="w-tbl" class="pb tight"></div></div>
    <div class="panel"><div class="ph"><h3>Portfolio</h3></div><div class="pb"><div class="kv"><div><div class="k">Market value</div><div class="v">${crore(tv)}</div></div><div><div class="k">Cost</div><div class="v">${crore(tc)}</div></div><div><div class="k">Unrealized P&amp;L</div><div class="v ${cls(tv - tc)}">${crore(tv - tc)} ${tc ? pct(tv / tc - 1) : ''}</div></div><div><div class="k">Positions</div><div class="v">${rows.filter(r => r.w.sh).length} / ${rows.length}</div></div></div>
    <div class="sect">Sector concentration</div>${Object.entries(bySec).sort((a, b) => b[1] - a[1]).map(([s, v]) => `<div style="display:flex;gap:8px;align-items:center;margin:4px 0" class="small"><span style="width:160px">${esc(s)}</span><div class="bar" style="flex:1"><i style="width:${(v / tv * 100).toFixed(1)}%;background:var(--blue)"></i></div><span class="mono">${pct(v / tv, 0, false)}</span></div>`).join('') || '<div class="dim small">Add positions with shares to see exposure.</div>'}
    <div class="note">Alerts use the latest scan and the live monitor: accumulation-zone entry, early/confirmed signals, breakout, distribution, exit risk, delivery surge, promoter pledge ≥ 20%, ML downside ≥ 50%. The Live Alerts tab can filter to this list. No stop losses are used.</div></div></div></div>`;
  table($('#w-tbl'), [COL.t, COL.px, COL.c1, { k: 'sh', h: 'Shares', f: r => r.w.sh ? int(r.w.sh) : '—' }, { k: 'avg', h: 'Avg ₹', f: r => r.w.avg ? px(r.w.avg) : '—' }, { k: 'pnl', h: 'P&L', f: r => isN(r.pnl) ? `<span class="${cls(r.pnl)}">${crore(r.pnl)} ${pct(r.pnlp)}</span>` : '—' }, COL.dec, { k: 'hold', h: 'Holder action', l: 1, f: r => esc(r.hold || '—') }, COL.zone, COL.t1,
    { k: 'al', h: 'Alerts', l: 1, f: r => `<div class="ev">${r.al.map(([c, a]) => `<span class="chip ${c}">${a}</span>`).join('')}</div>` }, { k: 'note', h: 'Note', l: 1, f: r => `<span class="dim">${esc(r.w.note || '')}</span>` }, { k: 'x', h: '', f: r => `<button class="btn" data-del="${esc(r.t)}" aria-label="Remove ${esc(r.t)}">✕</button>` }], rows, { empty: 'Your watchlist is empty. Add a symbol above, or open any stock and tap “Add to watchlist”.' });
  $$('[data-del]', el).forEach(b => b.onclick = e => { e.stopPropagation(); saveW(loadW().filter(w => w.t !== b.dataset.del)); renderWatch(); });
  $('#w-add').onclick = () => { const t = $('#w-t').value.trim().toUpperCase().replace(/\.NS$/, ''); if (!t) return; const w = loadW().filter(x => x.t !== t);
    w.push({ t, sh: +$('#w-sh').value || 0, avg: +$('#w-avg').value || 0, note: $('#w-note').value.trim(), added: new Date().toISOString().slice(0, 10) }); saveW(w); renderWatch(); };
}

// ---------- DATA & METHOD ----------
function runSteps() { return (D.runlog?.steps || []).filter(s => !/backtest|rule_set/.test(s.step)); }
function renderMethod() {
  const el = $('#tab-method'), m = D.meta, u = m.universe || {};
  el.innerHTML = `<div class="grid g2"><div class="panel"><div class="ph"><h3>Data sources &amp; freshness</h3></div><div class="pb tight" id="m-src"></div></div>
  <div class="panel"><div class="ph"><h3>Universe</h3><span class="sub">NSE EQ / BE / BZ series · rebuilt daily</span></div><div class="pb"><div class="kv">
    <div><div class="k">NSE listings</div><div class="v">${int(u.discovered)}</div></div><div><div class="k">With price data</div><div class="v">${int(u.with_data)}</div></div>
    <div><div class="k">Analyzed (liquid)</div><div class="v">${int(u.passed)}</div></div><div><div class="k">Price &lt; ₹20</div><div class="v">${int(u.price_lt_20)}</div></div>
    <div><div class="k">Turnover &lt; ₹3 cr</div><div class="v">${int(u.turnover_lt_3cr)}</div></div><div><div class="k">&lt;150 bars</div><div class="v">${int(u.history_lt_150_bars)}</div></div></div>
    <div class="sect">Listings / delistings since previous run</div><div class="small"><span class="pos">+${(u.changes?.added || []).length}</span> ${esc((u.changes?.added || []).slice(0, 40).map(sym).join(', '))}<br><span class="neg">−${(u.changes?.removed || []).length}</span> ${esc((u.changes?.removed || []).slice(0, 40).map(sym).join(', '))}</div></div></div></div>
  <div class="grid g2" style="margin-top:12px"><div class="panel"><div class="ph"><h3>Methodology</h3></div><div class="pb small" style="line-height:1.6">
    <p><b class="amb">Accumulation score (0–100)</b> — the same eight price/volume methods as the US engine: money-flow divergence (OBV &amp; A/D slope vs price, 18%), relative strength vs Nifty 500 &amp; NSE industry peers with RS-line leadership (16%), up/down volume (14%), volatility contraction (12%), support absorption / springs / higher lows (12%), Chaikin Money Flow (10%), volume dry-up → expansion (10%), trend structure (8%).</p>
    <p><b class="amb">Distribution score</b> — churn without progress near highs, negative divergence, lower highs, RS deterioration, down-volume dominance, breakdown below 50DMA/50d VWAP, exhaustion, failed breakouts.</p>
    <p><b class="amb">Smart-money flow score (India)</b> — delivery % 5d vs 20d with price up (+15), ≥3 high-delivery up days in 10 (+10) or down days (−10), larger average trade size (+5); institutional bulk/block net buying by ≥2 / 1 clients (+25 / +15, block +10, net selling −10, HFT &amp; prop-desk churn removed); promoter/insider market buying (+20 / +10, heavy selling −10); non-promoter SAST acquisition (+12); promoter holding +1pp q/q (+10) or −2pp (−10), pledge ≥20% (−10), pledge falling (+5); futures long buildup (+10), short covering (+5), short buildup (−10); absorption and gap-and-hold volume prints.</p>
    <p><b class="amb">Decisions</b> — ACCUMULATE: accumulation phase, score <b>${esc(m.rules?.acc_band || '55-60')}</b>, upside to T1 ≥ 2× the ML-expected 60-session drawdown, P(≥10% drawdown in 60d) ≤ 50%, distribution &lt; 50${m.rules?.regime_gate === false ? '' : ', and the <b>accumulation gate</b> open (Nifty 500 above its 50 &amp; 200 DMA, ≥45% of liquid stocks above their 50DMA)'}. STRONG ACCUMULATE adds P(≤35%), flow ≥ 25 and upside ≥ 2.5:1. Otherwise WAIT / HOLD / DO NOT SELL YET / PARTIAL PROFIT BOOKING / SELL / DO NOT ACCUMULATE.</p>
    <p><b class="amb">Early starter</b> — a fresh early pattern with every hard gate passing (ML 20d downside, upside ≥ 2:1, no distribution, regime not risk-off, promoter pledge &lt; 20%): 25% starter, limit ladder through the zone, 30% add on a close above the breakout.</p>
    <p><b class="amb">Levels</b> — zone around the 120-day volume Point of Control (or 50d VWAP) inside the 40-day base; secondary zone at base support; breakout = base high + 0.1 ATR; T1 = measured move; T2 = 2× measured move. <b>No stop losses</b> — downside is managed with calibrated ML drawdown probabilities and the exit-risk rule.</p>
    <p><b class="amb">ML downside model</b> — the live model is picked each week from several candidates (gradient boosting, LightGBM, XGBoost, Extra-Trees, logistic regression and an ensemble) by walk-forward out-of-sample tests on NSE history, with Nifty 500 trend and India VIX as context; sigmoid-calibrated, retrained weekly. Costs assumed 0.3% round trip (STT, stamp duty, exchange charges, brokerage).</p>
    <p><b class="amb">Live monitor</b> — a Cloudflare cron checks the watchlist every minute from 9:15 to 15:30 IST (5 min pre/post, 30 min otherwise) and records alerts in a database, so nothing is missed when the dashboard is closed.</p></div></div>
  <div class="panel"><div class="ph"><h3>Last run log</h3><span class="sub">${esc(istFmt(m.generated_utc))}</span></div><div class="pb tight" id="m-log"></div></div></div>
  <div class="foot">${esc(m.disclaimer)}</div>`;
  table($('#m-src'), [{ k: 'source', h: 'Source', l: 1, f: r => `<span class="hi">${esc(r.source)}</span>` }, { k: 'use', h: 'Used for', l: 1, f: r => `<span class="dim">${esc(r.use)}</span>` }, { k: 'freshness', h: 'Freshness', l: 1, f: r => esc(r.freshness || '') }, { k: 'reliability', h: 'Reliability', l: 1, f: r => `<span class="dim">${esc(r.reliability || '')}</span>` }, { k: 'status', h: 'Status', l: 1, f: r => `<span class="${String(r.status).includes('fail') ? 'bad' : /ok/.test(r.status || '') ? 'ok' : 'warn'}">${esc(r.status)}</span>` }], m.sources || [], { nofilter: 1 });
  const drawLog = () => table($('#m-log'), [{ k: 'step', h: 'Step', l: 1, f: r => esc(r.step.replace(/_/g, ' ')) }, { k: 'status', h: 'Status', l: 1, f: r => `<span class="${r.status === 'ok' ? 'ok' : r.status === 'failed' ? 'bad' : 'warn'}">${esc(r.status)}</span>` }, { k: 'detail', h: 'Detail', l: 1, f: r => `<span class="dim" style="white-space:normal">${esc(String(r.detail || '').slice(0, 160))}</span>` }], runSteps(), { nofilter: 1 });
  if (D.runlog) drawLog(); else j('data/runlog.json').then(b => { D.runlog = b; drawLog(); }).catch(() => {});
}

// ---------- STATUS ----------
function renderStatus() {
  const el = $('#tab-status'), m = D.meta, L = D.live;
  const today = (D.alerts || []).filter(x => x.ts * 1000 > Date.now() - 86400e3).length;
  el.innerHTML = `<div class="grid g2"><div class="panel"><div class="ph"><h3>Schedule</h3><span class="sub">IST · free and always on</span></div><div class="pb tight"><table class="t"><tbody>
      <tr><td class="l hi">Live monitor (Cloudflare cron)</td><td class="l" style="white-space:normal">every minute 9:15–15:30 · every 5 min pre/post · every 30 min otherwise</td><td class="l ${L ? 'pos' : 'neg'}">${L ? 'running · last ' + fmtAge(Date.now() - tsOf(L.asof)) + ' ago' : 'not reachable'}</td></tr>
      <tr><td class="l hi">Full NSE scan (GitHub Actions)</td><td class="l" style="white-space:normal">weekdays 20:00 · after NSE publishes delivery, F&amp;O and deal files</td><td class="l">${m.mode === 'full' ? 'last run ' + esc(istFmt(m.generated_utc)) : ''}</td></tr>
      <tr><td class="l hi">Late refresh</td><td class="l" style="white-space:normal">weekdays 23:00 · catches late NSE files</td><td class="l">${m.mode === 'light' ? 'last run ' + esc(istFmt(m.generated_utc)) : ''}</td></tr>
      <tr><td class="l hi">ML retrain + full scan</td><td class="l">Sunday 09:00</td><td class="l">${m.ml_trained_utc ? 'model trained ' + esc(istFmt(m.ml_trained_utc)) : ''}</td></tr></tbody></table></div>
      <div class="note">GitHub Actions cron can start a few minutes late. The dashboard re-checks for a new scan every 5 minutes and live prices every 30 seconds.</div></div>
    <div class="panel"><div class="ph"><h3>Data snapshot</h3></div><div class="pb"><div class="kv">
      <div><div class="k">As-of bar (NSE close)</div><div class="v">${esc(m.asof_bar)}</div></div><div><div class="k">Scan built</div><div class="v">${esc(m.generated_ist)}</div></div>
      <div><div class="k">Live prices</div><div class="v">${L ? istFmt(L.asof) : '—'}</div></div><div><div class="k">Alerts today</div><div class="v">${today}</div></div>
      <div><div class="k">Stocks analyzed</div><div class="v">${int(m.universe?.passed)}</div></div><div><div class="k">Hosting</div><div class="v small">Cloudflare Worker + D1 (no server to sleep)</div></div></div></div></div></div>
    <div class="panel" style="margin-top:12px"><div class="ph"><h3>Last scan run log</h3><span class="sub">${esc(D.runlog?.started || '')}</span></div><div class="pb tight" id="st-log"></div></div>`;
  table($('#st-log'), [{ k: 'step', h: 'Step', l: 1, f: r => esc(r.step.replace(/_/g, ' ')) }, { k: 'status', h: 'Status', l: 1, f: r => `<span class="${r.status === 'ok' ? 'pos' : r.status === 'failed' ? 'neg' : 'amb'}">${esc(r.status)}</span>` }, { k: 'detail', h: 'Detail', l: 1, f: r => `<span class="small" style="white-space:normal">${esc(r.detail || '')}</span>` }], runSteps(), { nofilter: 1 });
}

// ---------- SEARCH + KEYS ----------
function initSearch() {
  const q = $('#q'), res = $('#qres'); let sel = 0, items = [];
  if (window.innerWidth < 700) q.placeholder = 'Symbol + Enter';
  const draw = () => { res.innerHTML = items.map((r, i) => `<div class="${i === sel ? 'sel' : ''}" data-t="${esc(r.t)}"><b>${esc(r.t)}</b><span class="dim" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.n)}</span>${badge(r.dec)}</div>`).join(''); res.style.display = items.length ? 'block' : 'none';
    $$('div', res).forEach(d => d.onmousedown = () => { openTicker(d.dataset.t); q.value = ''; items = []; draw(); }); };
  q.oninput = () => { const s = q.value.trim().toUpperCase(); sel = 0; if (!s) { items = []; return draw(); }
    items = D.rows.filter(r => r.t.startsWith(s)).sort((a, b) => a.t.length - b.t.length).slice(0, 8);
    if (items.length < 8) items = items.concat(D.rows.filter(r => !r.t.startsWith(s) && (r.n || '').toUpperCase().includes(s)).slice(0, 8 - items.length)); draw(); };
  q.onkeydown = e => { if (e.key === 'ArrowDown') { sel = Math.min(sel + 1, items.length - 1); draw(); e.preventDefault(); } else if (e.key === 'ArrowUp') { sel = Math.max(sel - 1, 0); draw(); e.preventDefault(); }
    else if (e.key === 'Enter') { const t = items[sel]?.t || q.value.trim().toUpperCase(); if (t) openTicker(t); q.value = ''; items = []; draw(); q.blur(); } else if (e.key === 'Escape') { q.value = ''; items = []; draw(); q.blur(); } };
  q.onblur = () => setTimeout(() => { res.style.display = 'none'; }, 150);
  document.addEventListener('keydown', e => { if (e.key === '/' && document.activeElement !== q && !/input|select|textarea/i.test(document.activeElement.tagName)) { e.preventDefault(); q.focus(); } if (e.key === 'Escape') closeDrawer(); });
  $('#scrim').onclick = closeDrawer;
}
function initKeys() {
  let fi = -1;
  document.addEventListener('keydown', e => {
    if (/input|select|textarea/i.test(document.activeElement.tagName) || $('#drawer').classList.contains('on')) return;
    if (/^[1-9]$/.test(e.key)) { const b = $$('#tabs button')[+e.key - 1]; if (b) showTab(b.dataset.tab); fi = -1; return; }
    const rows = $$('#tab-' + cur + ' table.t tbody tr[data-t]').filter(r => r.dataset.t && D.by[r.dataset.t]); if (!rows.length) return;
    if (e.key === 'j' || e.key === 'ArrowDown') { fi = Math.min(rows.length - 1, fi + 1); e.preventDefault(); }
    else if (e.key === 'k' || e.key === 'ArrowUp') { fi = Math.max(0, fi - 1); e.preventDefault(); }
    else if (e.key === 'Enter' && fi >= 0 && rows[fi]) { openTicker(rows[fi].dataset.t); return; } else return;
    rows.forEach((r, i) => r.classList.toggle('kf', i === fi)); rows[fi]?.scrollIntoView({ block: 'nearest' });
  });
}

// ---------- DRAWER (stock research panel) ----------
let dCharts = [];
let lastFocus = null;
function closeDrawer() {
  if (!$('#drawer').classList.contains('on')) return;
  $('#drawer').classList.remove('on'); $('#drawer').setAttribute('aria-hidden', 'true'); $('#scrim').classList.remove('on'); document.body.style.overflow = '';
  dCharts.forEach(c => { try { c.remove(); } catch { /* gone */ } }); dCharts = []; history.replaceState(null, '', '#' + cur); if (lastFocus && lastFocus.focus) lastFocus.focus();
}
async function openTicker(t) {
  t = sym(String(t).toUpperCase()); const row = D.by[t]; const inner = $('#drawer-inner');
  lastFocus = document.activeElement;
  $('#drawer').classList.add('on'); $('#drawer').setAttribute('aria-hidden', 'false'); $('#scrim').classList.add('on'); document.body.style.overflow = 'hidden'; $('#drawer').scrollTop = 0;
  if (!row) { inner.innerHTML = `<div class="dh"><span class="tk">${esc(t)}</span><button class="x" onclick="closeDrawer()" aria-label="Close">✕</button></div><div class="dbody"><div class="callout">${esc(t)} is not in today's analyzed universe (filtered for price ≥ ₹20, median daily turnover ≥ ₹3 crore and ≥150 sessions of history, or not an EQ/BE-series NSE stock).</div></div>`; return; }
  inner.innerHTML = `<div class="dh"><span class="tk">${esc(t)}</span><span class="nm">${esc(row.n)}<br>NSE · ${esc(row.sec)} · ${esc(row.sz === 'Unlisted in indices' ? 'outside Nifty size indices' : row.sz + ' cap')}${row.fno ? ' · F&amp;O' : ''}</span><span class="px">₹${px(row.px)} <span class="${cls(row.c1)} small">${pct(row.c1)}</span>${row._live ? '<span class="livetag">LIVE</span>' : ''}</span>${badge(row.dec)}<button class="x" onclick="closeDrawer()" aria-label="Close">✕</button></div><div class="dbody"><div class="dim">Loading research file…</div></div>`;
  $('.dh .x', inner).focus();
  history.replaceState(null, '', '#' + cur + '/' + t);
  let d;
  try { d = await j(`data/detail/${encodeURIComponent(t)}.json`); } catch (e) { $('.dbody', inner).innerHTML = `<div class="callout red">Research file unavailable (${esc(e.message)}).</div>`; return; }
  const L = d.levels, r = d.row, ml = d.ml || {};
  if (row._live && isN(row.px)) { r.px = row.px; L.price = row.px; L.rr_now = isN(r.edd) ? (L.t1 / row.px - 1) / Math.max(r.edd, 0.01) : L.rr_now; }
  const watched = loadW().some(w => w.t === t);
  const lbl = r.lbl ? `<div class="lbl ${r.lbl.startsWith('EARLY') ? 'early' : r.lbl.startsWith('DO NOT SELL') ? 'hold' : 'wait'}">${esc(r.lbl)}</div>` : '';
  const fe = d.flow_evidence || [];
  const smart = [isN(r.dp) ? `delivery ${f2(r.dp, 0)}%${isN(r.dpr) ? ` (${f2(r.dpr, 2)}× 20d)` : ''}` : null, r.ibuy ? `${r.ibuy} institutional deal buyer${r.ibuy > 1 ? 's' : ''}` : null, r.insb ? `${r.insb} insider buyer${r.insb > 1 ? 's' : ''}` : null,
    isN(r.promc) ? `promoter ${r.promc > 0 ? '+' : ''}${f2(r.promc, 2)}pp q/q` : null, r.oib ? r.oib.toLowerCase() : null].filter(Boolean);
  const q5 = [
    ['1 · Is someone potentially accumulating?', `${accBar(r.acc)}<div class="small" style="margin-top:4px">${esc(d.phase_name)}. ${r.acc >= 55 ? 'Multiple footprints consistent with accumulation (estimated).' : r.acc >= 40 ? 'Some footprints; not conclusive.' : 'Little evidence of accumulation.'}</div>`],
    ['2 · Is smart money confirming?', `${flowBar(r.flow)}<div class="small" style="margin-top:4px">${smart.length ? esc(smart.join(' · ')) : 'No NSE flow footprints (delivery, deals, disclosures, OI) right now.'}</div>`],
    ['3 · Good accumulation price now?', `Zone ₹${px(L.zone[0])}–${px(L.zone[1])} (${esc(L.zone_source)}). Price is ${r.px < L.zone[0] ? 'below' : r.px <= L.zone[1] ? '<b class="pos">inside</b>' : `<b class="amb">${pct(r.px / L.zone[1] - 1, 1)} above</b>`} the zone.`],
    ['4 · More upside than downside?', `Upside to T1 ₹${px(L.t1)} (${pct(L.t1 / L.price - 1, 1)}) vs ML-expected drawdown ${isN(r.edd) ? '-' + (r.edd * 100).toFixed(1) + '%' : '—'} → <b>${rrf(L.rr_now)}:1</b> now · ${rrf(L.rr_zone)}:1 in zone. Downside P (≥10%/60d) ${pdc(r.pd10_60)}.`],
    ['5 · Hold / add / reduce / sell?', `${badge(r.dec)}<div class="small" style="margin-top:4px">Existing holders: <b>${esc(r.hold)}</b> · horizon 20–60 trading days</div>`],
  ];
  const ladder = [['T2 (2× measured move)', L.t2, '#a67cff'], ['T1 (first profit-taking)', L.t1, '#3fa9f5'], ['ML 90th-pct 60d level', L.ml_p90_level_60d, '#3fa9f5'], ['Breakout confirmation', L.breakout, '#f5a623'], ['Current price', L.price, '#eef3f8'], ['50-day VWAP', L.vwap50, '#7d8a99'],
    ['Ideal accumulation zone (top)', L.zone[1], '#1fd17a'], ['Ideal accumulation zone (bottom)', L.zone[0], '#1fd17a'], ['Secondary zone (top)', L.secondary[1], '#0f8f52'], ['Secondary zone (bottom)', L.secondary[0], '#0f8f52'],
    ['Support: 40-day low', L.support[0], '#566273'], ['ML expected 60d low', L.ml_expected_low_60d, '#ff4d5e'], ['Support: 52-week low', L.support[1], '#566273']].filter(x => isN(x[1])).sort((a, b) => b[1] - a[1]);
  const comp = (arr, col) => arr.map(c => `<tr><td class="l" style="white-space:normal"><b class="hi">${esc(c.text)}</b></td><td>${(c.w * 100).toFixed(0)}%</td><td style="width:120px"><div class="cellbar"><span>${(c.v * 100).toFixed(0)}</span><div class="bar" style="width:70px"><i style="width:${c.v * 100}%;background:${col}"></i></div></div></td></tr>`).join('');
  const hd = d.holding, fo = d.fno;
  $('.dbody', inner).innerHTML = `${lbl}
    <div class="q5">${q5.map(([k, v]) => `<div><div class="k">${k}</div>${v}</div>`).join('')}</div>
    <div style="display:flex;gap:8px;margin:10px 0;flex-wrap:wrap"><button class="btn ${watched ? '' : 'pri'}" id="d-watch">${watched ? '★ In watchlist' : '☆ Add to watchlist'}</button>
      <a class="btn" href="https://www.nseindia.com/get-quotes/equity?symbol=${encodeURIComponent(t)}" target="_blank" rel="noopener">NSE quote ↗</a>
      <a class="btn" href="https://www.screener.in/company/${encodeURIComponent(t)}/" target="_blank" rel="noopener">Screener ↗</a></div>
    <div class="panel" style="margin:10px 0"><div class="ph"><h3>ML downside probability</h3><span class="sub">walk-forward selected model on NSE history · calibrated · replaces stop losses</span></div><div class="pb">${isN(ml.p10_60) ? `<div class="kv">
      ${[['P(≥5%) 20d', ml.p5_20], ['P(≥10%) 20d', ml.p10_20], ['P(≥20%) 20d', ml.p20_20], ['P(≥5%) 60d', ml.p5_60], ['<b>P(≥10%) 60d</b>', ml.p10_60], ['P(≥20%) 60d', ml.p20_60]].map(([k, v]) => `<div><div class="k">${k}</div><div class="v" style="font-size:18px">${pdc(v)}</div></div>`).join('')}
      <div><div class="k">ML exp. max DD 60d</div><div class="v neg">${pct(ml.exp_mdd_60, 1)}</div></div><div><div class="k">10th / 90th pct 60d return</div><div class="v"><span class="neg">${pct(ml.q10_60, 0)}</span> / <span class="pos">${pct(ml.q90_60, 0)}</span></div></div>
      <div><div class="k">P(top-decile 60d)</div><div class="v pos">${isN(ml.u60) ? (ml.u60 * 100).toFixed(0) + '%' : '—'}</div></div></div>
      <div class="note">Probability that price trades at least X% below today's close (intraday lows) within the next 20 / 60 sessions. Estimates, not guarantees.</div>` : '<span class="dim">ML estimate unavailable for this stock.</span>'}
      ${(d.early_signals || []).length ? `<div class="sect">Early-tier evidence (last 10 sessions)</div><div class="ev">${d.early_signals.map(x => `<span class="chip a" title="${esc(x.source || '')}">${esc(x.date || '')} · ${esc(x.text)}</span>`).join('')}</div>` : ''}
      ${(d.gates || []).length ? `<div class="sect">Early-entry gates ${d.tranche?.starter_ok ? '<span class="chip g">STARTER ALLOWED</span>' : '<span class="chip r">STARTER BLOCKED</span>'}</div><div class="ev">${d.gates.map(g => `<span class="chip ${g.ok === true ? 'g' : g.ok === false ? (g.hard ? 'r' : 'a') : ''}" title="${g.hard ? 'hard gate' : 'flag only'}">${g.ok === true ? '✓' : g.ok === false ? '✗' : '?'} ${esc(g.k)} · ${esc(g.v)}</span>`).join('')}</div>` : ''}
      ${d.tranche ? `<div class="sect">Tranche accumulation plan · size ${f2(d.tranche.size_multiplier, 2)}× normal</div><table class="t tranche"><thead><tr><th class="l">Leg</th><th>% of position</th><th class="l">Order</th><th>Price ₹</th><th>vs last</th></tr></thead><tbody>${d.tranche.legs.map(l => `<tr><td class="l">${esc(l.leg)}</td><td>${l.pct}%</td><td class="l dim">${esc(l.type)}</td><td>${px(l.px)}</td><td class="${cls(l.px / r.px - 1)}">${pct(l.px / r.px - 1, 1)}</td></tr>`).join('')}</tbody></table><div class="note">${esc(d.tranche.note)} Avg cost if starter + ladder fill: ₹${px(d.tranche.avg_cost_if_ladder_filled)}.</div>` : ''}
      ${(d.leader_signals || []).length ? `<div class="sect">Leader setups (last 5 sessions)</div><div class="ev">${d.leader_signals.map(x => `<span class="chip g">${esc(x.date)} · ${esc(x.text)}</span>`).join('')}</div>` : ''}</div></div>
    <div class="grid g2">
      <div class="panel"><div class="ph"><h3>Price · levels</h3><span class="sub">daily, ${esc(d.asof)} · SMA50 <span class="sw" style="background:#3fa9f5"></span> SMA200 <span class="sw" style="background:#f5a623"></span></span></div><div class="pb tight"><div id="d-chart" style="height:380px"></div><div class="pane-l">ACC / DIST SCORE</div><div id="d-score" style="height:100px;border-top:1px solid var(--line)"></div><div class="pane-l">OBV · ACCUMULATION/DISTRIBUTION LINE</div><div id="d-obv" style="height:110px;border-top:1px solid var(--line)"></div><div class="pane-l">DELIVERY % (NSE, LAST 30 SESSIONS)</div><div id="d-dlv" style="height:90px;border-top:1px solid var(--line)"></div></div></div>
      <div class="panel"><div class="ph"><h3>Level ladder</h3><span class="sub">ATR ₹${px(L.atr)}</span></div><div class="pb tight"><table class="t ladder"><tbody>${ladder.map(([k, v, c]) => `<tr class="${k === 'Current price' ? 'cur' : ''}"><td><span class="sw" style="background:${c}"></span>${k}</td><td>${px(v)}</td><td class="${cls(v / L.price - 1)}">${k === 'Current price' ? '' : pct(v / L.price - 1, 1)}</td></tr>`).join('')}</tbody></table>
        <div class="note">${esc(d.risk_rule || '')}<br>Zones are <b>estimated</b> from volume-at-price and VWAP — not actual institutional order prices.</div></div></div>
    </div>
    <div class="sect">Why this signal</div><div class="ev">${(d.reasons || []).map(x => `<span class="chip a">${esc(x)}</span>`).join('') || '<span class="dim small">No strong accumulation evidence.</span>'}</div>
    <div class="grid g2" style="margin-top:10px">
      <div class="panel"><div class="ph"><h3>Accumulation evidence</h3><span class="sub">score ${f2(r.acc, 0)} · Δ5d ${f2(r.acc_d5, 0)}</span></div><div class="pb tight"><table class="t"><thead><tr><th class="l">Method</th><th>Wt</th><th>Score</th></tr></thead><tbody>${comp(d.components || [], 'var(--green)')}</tbody></table></div></div>
      <div class="panel"><div class="ph"><h3>Distribution evidence</h3><span class="sub">score ${f2(r.dist, 0)}</span></div><div class="pb tight"><table class="t"><thead><tr><th class="l">Method</th><th>Wt</th><th>Score</th></tr></thead><tbody>${comp(d.dcomponents || [], 'var(--red)')}</tbody></table></div></div>
    </div>
    <div class="panel" style="margin-top:10px"><div class="ph"><h3>Smart-money footprints</h3><span class="sub">flow score ${f2(r.flow, 0)} · every item sourced &amp; dated</span></div><div class="pb tight"><table class="t"><thead><tr><th class="l">Type</th><th class="l">Date</th><th class="l">Evidence</th><th class="l">Source · delay</th><th>Pts</th></tr></thead><tbody>${fe.map(e => `<tr><td class="l amb">${esc(e.type)}</td><td class="l">${esc(e.date || '—')}</td><td class="l" style="white-space:normal">${esc(e.text)}</td><td class="l dim" style="white-space:normal">${esc(e.source)} · ${esc(e.delay)}</td><td class="${e.points > 0 ? 'pos' : e.points < 0 ? 'neg' : 'dim'}">${e.points > 0 ? '+' : ''}${e.points}</td></tr>`).join('') || '<tr><td class="l dim" colspan="5">No NSE flow footprints recorded.</td></tr>'}</tbody></table></div></div>
    <div class="grid g2" style="margin-top:10px">
      <div class="panel"><div class="ph"><h3>Bulk &amp; block deals</h3><span class="sub">30 days · prop/HFT flagged</span></div><div class="pb tight">${(d.deals || []).length ? `<table class="t"><thead><tr><th class="l">Date</th><th class="l">Client</th><th class="l">Side</th><th>Qty</th><th>Price ₹</th><th class="l">Type</th></tr></thead><tbody>${d.deals.map(x => `<tr><td class="l">${esc(x.date)}</td><td class="l ${x.inst ? 'hi' : 'dim'}" style="white-space:normal">${esc(x.client)}${x.prop ? ' <span class="chip">prop/HFT</span>' : ''}</td><td class="l ${x.side === 'B' ? 'pos' : 'neg'}">${x.side === 'B' ? 'BUY' : 'SELL'}</td><td>${qty(x.qty)}</td><td>${px(x.price)}</td><td class="l">${esc(x.kind)}</td></tr>`).join('')}</tbody></table>` : '<div class="pb dim small">No bulk or block deals in 30 days.</div>'}</div></div>
      <div class="panel"><div class="ph"><h3>Promoter &amp; insider trades</h3><span class="sub">SEBI PIT · 90 days</span></div><div class="pb tight">${(d.insider || []).length ? `<table class="t"><thead><tr><th class="l">Date</th><th class="l">Person</th><th class="l">Type</th><th class="l">Mode</th><th>Value</th></tr></thead><tbody>${d.insider.map(x => `<tr><td class="l">${esc(x.date || '—')}</td><td class="l" style="white-space:normal">${esc(x.who)} <span class="dim small">${esc(x.cat)}</span></td><td class="l">${esc(x.type)}</td><td class="l dim">${esc(x.mode)}</td><td>${isN(x.val) ? '₹' + f2(x.val / 1e7, 2) + ' cr' : '—'}</td></tr>`).join('')}</tbody></table>` : '<div class="pb dim small">No promoter or insider market trades found in 90 days.</div>'}</div></div>
    </div>
    <div class="grid g2" style="margin-top:10px">
      <div class="panel"><div class="ph"><h3>Promoter holding &amp; pledge</h3><span class="sub">NSE shareholding pattern · quarterly</span></div><div class="pb">${hd ? `<div class="kv"><div><div class="k">Promoter holding</div><div class="v">${f2(hd.promoter_pct, 2)}%</div></div><div><div class="k">Change q/q</div><div class="v ${cls(hd.promoter_chg)}">${isN(hd.promoter_chg) ? (hd.promoter_chg > 0 ? '+' : '') + f2(hd.promoter_chg, 2) + ' pp' : '—'}</div></div><div><div class="k">Pledged (of promoter)</div><div class="v ${isN(hd.pledged_pct) && hd.pledged_pct >= 20 ? 'neg' : ''}">${isN(hd.pledged_pct) ? f2(hd.pledged_pct, 1) + '%' : '—'}</div></div><div><div class="k">Pledge change</div><div class="v ${cls(-(hd.pledge_chg || 0))}">${isN(hd.pledge_chg) ? (hd.pledge_chg > 0 ? '+' : '') + f2(hd.pledge_chg, 1) + ' pp' : '—'}</div></div></div>
        ${(hd.quarters || []).length ? `<table class="t" style="margin-top:8px"><thead><tr><th class="l">Quarter</th><th>Promoter %</th><th>Public %</th></tr></thead><tbody>${hd.quarters.map(q => `<tr><td class="l">${esc(q.date)}</td><td>${f2(q.promoter, 2)}</td><td>${f2(q.public, 2)}</td></tr>`).join('')}</tbody></table>` : ''}` : '<div class="dim small">Not checked this run (only the ~220 most relevant stocks get shareholding and pledge lookups each day).</div>'}
        ${(d.sast || []).length ? `<div class="sect">SAST acquisitions</div><div class="ev">${d.sast.map(x => `<span class="chip a">${esc(x.date)} · ${esc(x.acquirer)} ${esc(x.type || '')} → ${isN(x.after_pct) ? f2(x.after_pct, 2) + '%' : '?'}</span>`).join('')}</div>` : ''}</div></div>
      <div class="panel"><div class="ph"><h3>F&amp;O positioning</h3><span class="sub">NSE F&amp;O bhavcopy</span></div><div class="pb">${fo ? `<div class="kv"><div><div class="k">Futures OI 5d</div><div class="v ${cls(fo.oi_chg5)}">${pct(fo.oi_chg5)}</div></div><div><div class="k">Price 5d</div><div class="v ${cls(fo.px_chg5)}">${pct(fo.px_chg5)}</div></div><div><div class="k">5-day buildup</div><div class="v ${/Long build|Short cov/.test(fo.buildup || '') ? 'pos' : fo.buildup ? 'neg' : 'dim'}">${esc(fo.buildup || 'none')}</div></div><div><div class="k">Today</div><div class="v small">OI ${pct(fo.oi_chg1)} · px ${pct(fo.px_chg1)} · ${esc(fo.buildup1d || '—')}</div></div><div><div class="k">Put/Call (OI)</div><div class="v">${f2(fo.pcr, 2)}</div></div><div><div class="k">Futures OI</div><div class="v">${qty(fo.fut_oi)}</div></div></div>` : '<div class="dim small">Not in the F&amp;O segment.</div>'}</div></div>
    </div>`;
  $('#d-watch').onclick = () => { const on = toggleWatch(t); $('#d-watch').textContent = on ? '★ In watchlist' : '☆ Add to watchlist'; $('#d-watch').classList.toggle('pri', !on); };
  drawTickerChart(d);
}
function sigMarkers(d, bars) {
  const first = bars[0][0], mk = [], seen = new Set();
  [...(d.leader_signals || []), ...(d.early_signals || [])].forEach(x => { const dt = x.date; if (!dt || dt < first || seen.has(dt + x.k)) return; seen.add(dt + x.k);
    mk.push({ time: dt, position: 'belowBar', color: (d.early_signals || []).includes(x) ? '#a67cff' : '#f5a623', shape: 'circle', text: (x.k || '').replace(/_/g, ' ').slice(0, 14) }); });
  return mk.sort((a, b) => a.time < b.time ? -1 : a.time > b.time ? 1 : 0);
}
function drawTickerChart(d) {
  dCharts.forEach(c => { try { c.remove(); } catch { /* gone */ } }); dCharts = [];
  const ch = lwChart($('#d-chart'), 380); dCharts.push(ch);
  const bars = d.bars.filter(b => isN(b[4]));
  const cs = ch.addCandlestickSeries({ upColor: '#1fd17a', downColor: '#ff4d5e', borderVisible: false, wickUpColor: '#1fd17a', wickDownColor: '#ff4d5e' });
  cs.setData(bars.map(b => ({ time: b[0], open: b[1], high: b[2], low: b[3], close: b[4] })));
  const vs = ch.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol' }); ch.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  vs.setData(bars.map(b => ({ time: b[0], value: b[5] || 0, color: b[4] >= b[1] ? 'rgba(31,209,122,.35)' : 'rgba(255,77,94,.35)' })));
  const line = (arr, color) => { const s = ch.addLineSeries({ color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false }); s.setData(d.bars.map((b, i) => ({ time: b[0], value: arr[i] })).filter(x => isN(x.value))); };
  line(d.sma50, '#3fa9f5'); line(d.sma200, '#f5a623');
  const L = d.levels;
  const pl = (p, color, title, style = 0, w = 1) => isN(p) && cs.createPriceLine({ price: p, color, lineWidth: w, lineStyle: style, axisLabelVisible: true, title });
  pl(L.zone[1], '#1fd17a', 'ACC ZONE', 0, 2); pl(L.zone[0], '#1fd17a', '', 0, 2); pl(L.secondary[1], '#0f8f52', '2ND ZONE', 2); pl(L.secondary[0], '#0f8f52', '', 2);
  pl(L.breakout, '#f5a623', 'BREAKOUT', 1); pl(L.ml_expected_low_60d, '#ff4d5e', 'ML EXP LOW 60D', 2); pl(L.t1, '#3fa9f5', 'T1', 1); pl(L.t2, '#a67cff', 'T2', 1);
  (d.tranche?.legs || []).forEach((g, i) => { if (i > 0 && i < 4) pl(g.px, 'rgba(245,166,35,.55)', `TRANCHE ${g.pct}%`, 3); });
  const mk = sigMarkers(d, bars); if (mk.length) cs.setMarkers(mk);
  ch.timeScale().fitContent();
  const c2 = lwChart($('#d-score'), 100); dCharts.push(c2);
  const a = c2.addLineSeries({ color: '#1fd17a', lineWidth: 1.5, title: 'ACC', priceLineVisible: false }); const b = c2.addLineSeries({ color: '#ff4d5e', lineWidth: 1.5, title: 'DIST', priceLineVisible: false });
  a.setData(d.bars.map((x, i) => ({ time: x[0], value: d.acc_hist[i] })).filter(x => isN(x.value))); b.setData(d.bars.map((x, i) => ({ time: x[0], value: d.dist_hist[i] })).filter(x => isN(x.value))); c2.timeScale().fitContent();
  let obv = 0, ad = 0; const o = [], adl = [];
  bars.forEach((bb, i) => { const v = bb[5] || 0; if (i) obv += bb[4] > bars[i - 1][4] ? v : bb[4] < bars[i - 1][4] ? -v : 0; const rng = bb[2] - bb[3]; ad += rng > 0 ? ((bb[4] - bb[3]) - (bb[2] - bb[4])) / rng * v : 0; o.push({ time: bb[0], value: obv }); adl.push({ time: bb[0], value: ad }); });
  const c3 = lwChart($('#d-obv'), 110); dCharts.push(c3);
  c3.addLineSeries({ color: '#3fa9f5', lineWidth: 1.3, title: 'OBV', priceFormat: { type: 'volume' }, priceLineVisible: false }).setData(o);
  c3.addLineSeries({ color: '#f5a623', lineWidth: 1.3, title: 'A/D', priceScaleId: 'left', priceFormat: { type: 'volume' }, priceLineVisible: false }).setData(adl);
  c3.applyOptions({ leftPriceScale: { visible: false } }); c3.timeScale().fitContent();
  ch.timeScale().subscribeVisibleLogicalRangeChange(rg => { if (rg) { c2.timeScale().setVisibleLogicalRange(rg); c3.timeScale().setVisibleLogicalRange(rg); } });
  const de = $('#d-dlv');
  if (d.delivery_series && d.delivery_dates) {
    const c4 = lwChart(de, 90); dCharts.push(c4);
    c4.addHistogramSeries({ color: 'rgba(255,153,51,.75)', title: 'DELIVERY %', priceFormat: { type: 'custom', formatter: v => v.toFixed(0) + '%' }, priceLineVisible: false })
      .setData(d.delivery_dates.map((t_, i) => isN(d.delivery_series[i]) ? { time: t_, value: d.delivery_series[i] } : null).filter(Boolean));
    c4.timeScale().fitContent();
  } else de.innerHTML = '<div class="note" style="border:0">Delivery data not available for this stock.</div>';
}
