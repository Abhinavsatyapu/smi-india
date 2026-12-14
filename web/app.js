/* SMI India dashboard - vanilla JS, no build step. Scan data: ./data/*.json (daily). Live: /api/live (Cloudflare cron, every minute in NSE hours). */
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fin = x => typeof x === 'number' && isFinite(x);
const inr = (x, d = 2) => fin(x) ? '₹' + x.toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d }) : '–';
const n = (x, d = 0) => fin(x) ? x.toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d }) : '–';
const pct = (x, d = 1, sign = true) => fin(x) ? (sign && x > 0 ? '+' : '') + (x * 100).toFixed(d) + '%' : '–';
const pp = (x, d = 0) => fin(x) ? (x * 100).toFixed(d) + '%' : '–';
const cls = x => fin(x) ? (x > 0 ? 'up' : x < 0 ? 'down' : '') : 'muted';
const cr = x => fin(x) ? (x >= 0 ? '+' : '−') + '₹' + Math.abs(x).toLocaleString('en-IN', { maximumFractionDigits: 0 }) + ' cr' : '–';
const PH = ['Markdown', 'Distribution', 'Confirmed accumulation', 'Late accumulation', 'Early accumulation', 'Markup', 'No clear phase'];
const DEC_PILL = { 'STRONG ACCUMULATE': 'p-acc', 'ACCUMULATE': 'p-acc', 'WAIT FOR BETTER ENTRY': 'p-wait', 'SELL / EXIT': 'p-dist',
  'PARTIAL PROFIT BOOKING': 'p-dist', 'HOLD / DO NOT SELL YET': 'p-hold', 'HOLD': 'p-hold', 'DO NOT ACCUMULATE': '' };
const DEC_SHORT = { 'STRONG ACCUMULATE': 'Strong accumulate', 'ACCUMULATE': 'Accumulate', 'WAIT FOR BETTER ENTRY': 'Wait for entry',
  'SELL / EXIT': 'Sell / exit', 'PARTIAL PROFIT BOOKING': 'Book partial', 'HOLD / DO NOT SELL YET': "Hold, don't sell", 'HOLD': 'Hold', 'DO NOT ACCUMULATE': 'Avoid' };
const pill = (dec, tier) => `<span class="pill ${DEC_PILL[dec] || 'p-hold'}">${esc(tier === 'EARLY' ? 'Early starter' : (DEC_SHORT[dec] || dec))}</span>`;
const D = { meta: null, rows: [], by: {}, regime: null, flows: null, early: null, sectors: [], live: null, alerts: [], ver: '' };
const rendered = {};
let cur = 'desk';

async function j(path, opt) {
  const r = await fetch(path + (path.includes('?') ? '&' : '?') + 'v=' + encodeURIComponent(D.ver || Date.now()), { cache: 'no-store', ...opt });
  if (!r.ok) throw new Error(path + ' ' + r.status);
  return r.json();
}

async function loadAll() {
  const meta = await j('data/meta.json');
  D.ver = meta.generated_utc; D.meta = meta;
  const [scan, regime, flows, early, sectors] = await Promise.all(['scan', 'regime', 'flows', 'early', 'sectors'].map(f => j(`data/${f}.json`).catch(() => null)));
  D.rows = scan ? scan.rows.map(r => Object.fromEntries(scan.cols.map((c, i) => [c, r[i]]))) : [];
  D.by = Object.fromEntries(D.rows.map(r => [r.t, r]));
  Object.assign(D, { regime, flows, early, sectors: sectors || [] });
  for (const k in rendered) delete rendered[k];
}

// ---------------- live (Cloudflare cron -> D1)
async function pollLive() {
  try {
    const r = await fetch('/api/live', { cache: 'no-store' });
    if (r.ok) {
      const x = await r.json();
      D.live = x.live; D.alerts = x.alerts || [];
      for (const [y, q] of Object.entries((D.live && D.live.quotes) || {})) {
        const row = D.by[y.replace(/\.NS$/, '')];
        if (row) { row.lpx = q.px; row.lc1 = q.chg; row.lrv = q.rvol; }
      }
    }
  } catch (e) { /* live is optional; scan data still renders */ }
  renderClock(); renderTape();
  if (cur === 'desk') renderDesk();
}

function renderClock() {
  const ph = D.live && D.live.phase;
  const label = ph === 'open' ? 'NSE open' : ph === 'pre' ? 'Pre-open' : 'NSE closed';
  const t = D.live && D.live.asof ? new Date(D.live.asof).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false }) : null;
  $('#clock').innerHTML = `<span class="dot ${ph === 'open' ? 'live' : ''}"></span>${esc(label)}${t ? ` · prices ${esc(t)} IST` : ''}`;
}

function renderTape() {
  const live = (D.live && D.live.indices) || {};
  const idx = (D.regime && D.regime.indices) || {};
  const order = ['^NSEI', '^NSEBANK', '^CRSLDX', '^CNXSC', '^CNXIT', '^INDIAVIX'];
  let h = order.filter(s => live[s] || idx[s]).map(s => {
    const L = live[s], E = idx[s] || {};
    const last = L ? L.last : E.last, d1 = L ? L.d1 : E.d1;
    return `<div class="tick"><span class="v">${n(last, s === '^INDIAVIX' ? 2 : 0)}</span><span class="${cls(s === '^INDIAVIX' ? -d1 : d1)}">${pct(d1, 2)}</span><div class="n">${esc((E.name || s).replace('^', ''))}</div></div>`;
  }).join('');
  const fd = (D.regime && D.regime.fii_dii) || [];
  if (fd.length) {
    const l = fd[fd.length - 1];
    h += `<div class="tick"><span class="v ${cls(l.FII)}">${cr(l.FII)}</span><div class="n">FII cash, ${esc(l.date)}</div></div>`;
    h += `<div class="tick"><span class="v ${cls(l.DII)}">${cr(l.DII)}</span><div class="n">DII cash, ${esc(l.date)}</div></div>`;
  }
  $('#tape').innerHTML = h;
}

// ---------------- generic sortable table
function table(el, cols, rows, opt = {}) {
  let sortK = opt.sort || null, dir = opt.dir || -1, limit = opt.limit || 150;
  const draw = () => {
    let rs = rows.slice();
    if (sortK) {
      const c = cols.find(c => c.k === sortK);
      const v = c.sv || (r => r[c.k]);
      rs.sort((a, b) => { const x = v(a), y = v(b); if (x == null) return 1; if (y == null) return -1; return (x > y ? 1 : x < y ? -1 : 0) * dir; });
    }
    const shown = rs.slice(0, limit);
    el.innerHTML = `<div class="tw"><table><thead><tr>${cols.map(c => `<th class="${c.num ? 'num' : ''} ${c.m ? 'hide-m' : ''}" data-k="${c.k}" ${sortK === c.k ? `aria-sort="${dir < 0 ? 'descending' : 'ascending'}"` : ''} scope="col">${esc(c.h)}</th>`).join('')}</tr></thead>
      <tbody>${shown.map((r, i) => `<tr data-i="${i}" tabindex="0">${cols.map(c => `<td class="${c.num ? 'num' : ''} ${c.t ? 't' : ''} ${c.m ? 'hide-m' : ''}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      ${rs.length > limit ? `<p><button class="seg-more" type="button">Show ${Math.min(150, rs.length - limit)} more of ${rs.length - limit}</button></p>` : ''}
      ${rs.length ? '' : `<p class="empty">${esc(opt.empty || 'Nothing matches.')}</p>`}`;
    $$('th', el).forEach(th => th.onclick = () => { const k = th.dataset.k; dir = sortK === k ? -dir : -1; sortK = k; draw(); });
    $$('tbody tr', el).forEach(tr => {
      const go = () => opt.onRow && opt.onRow(shown[+tr.dataset.i]);
      tr.onclick = go; tr.onkeydown = e => { if (e.key === 'Enter') go(); };
    });
    const more = $('.seg-more', el); if (more) more.onclick = () => { limit += 150; draw(); };
  };
  draw();
}

const spark = v => {
  if (!v || !v.length) return '';
  const pts = v.map((y, i) => y == null ? null : `${(i / (v.length - 1) * 70).toFixed(1)},${(19 - y / 99 * 18).toFixed(1)}`).filter(Boolean).join(' ');
  const up = (v[v.length - 1] ?? 0) >= (v[0] ?? 0);
  return `<svg class="spark" viewBox="0 0 70 20" aria-hidden="true"><polyline fill="none" stroke="${up ? 'var(--up)' : 'var(--down)'}" stroke-width="1.4" points="${pts}"/></svg>`;
};
const bar = (v, flow) => `${n(v)}<span class="bar ${flow ? 'flow' : ''}"><i style="width:${Math.max(0, Math.min(100, v || 0))}%"></i></span>`;
const px = r => fin(r.lpx) ? inr(r.lpx) : inr(r.px);
const chg = r => { const c = fin(r.lc1) ? r.lc1 : r.c1; return `<span class="${cls(c)}">${pct(c)}</span>`; };
const stock = r => `${esc(r.t)}<small>${esc(r.n)}</small>`;
const COL = {
  t: { k: 't', h: 'Stock', t: 1, f: stock, sv: r => r.t },
  dec: { k: 'dec', h: 'Call', f: r => pill(r.dec, r.tier), sv: r => r.score },
  px: { k: 'px', h: 'Price', num: 1, f: px },
  c1: { k: 'c1', h: '1d', num: 1, f: chg, sv: r => fin(r.lc1) ? r.lc1 : r.c1 },
  c5: { k: 'c5', h: '5d', num: 1, m: 1, f: r => `<span class="${cls(r.c5)}">${pct(r.c5)}</span>` },
  zone: { k: 'zl', h: 'Accumulate zone', num: 1, f: r => `${n(r.zl, 1)}–${n(r.zh, 1)}` },
  t1: { k: 't1', h: 'Target 1', num: 1, f: r => `${n(r.t1, 1)} <span class="muted">${pct(r.t1 / (r.lpx || r.px) - 1, 0)}</span>` },
  rr: { k: 'rr', h: 'Up / ML down', num: 1, f: r => fin(r.rr) ? r.rr.toFixed(1) + ':1' : '–' },
  pdd: { k: 'pd10_60', h: 'P(−10%, 60d)', num: 1, m: 1, f: r => pp(r.pd10_60) },
  acc: { k: 'acc', h: 'Accum.', num: 1, f: r => bar(r.acc) },
  flow: { k: 'flow', h: 'Flow', num: 1, f: r => bar(r.flow, 1) },
  dp: { k: 'dp', h: 'Delivery', num: 1, m: 1, f: r => fin(r.dp) ? `${n(r.dp)}%${fin(r.dpr) && r.dpr >= 1.3 ? ' <span class="up">↑</span>' : ''}` : '–' },
  oib: { k: 'oib', h: 'F&O OI', m: 1, f: r => r.oib ? `<span class="${/Long build|Short cov/.test(r.oib) ? 'up' : 'down'}">${esc(r.oib)}</span>` : '<span class="muted">–</span>' },
  ph: { k: 'ph', h: 'Phase', m: 1, f: r => esc(PH[r.ph]) },
  sp: { k: 'sp', h: '40d', m: 1, f: r => spark(r.sp), sv: r => r.c5 },
  exb: { k: 'exr', h: 'Exit risk', num: 1, f: r => r.exb ? `<span class="pill ${r.exb === 'EXIT' ? 'p-dist' : 'p-wait'}">${r.exb === 'EXIT' ? 'Exit' : 'Watch'}</span>` : pp(r.pd10_20) },
};

// ---------------- DESK
function gateBand() {
  const R = D.regime || {}, M = D.meta || {};
  const open = !!R.gate_ok;
  const ruleOff = M.rules && M.rules.regime_gate === false;
  const c = M.decision_counts || {};
  const early = D.rows.filter(r => r.tier === 'EARLY').length;
  const acc = (c['STRONG ACCUMULATE'] || 0) + (c['ACCUMULATE'] || 0) - early;
  const exit = (c['SELL / EXIT'] || 0) + (c['PARTIAL PROFIT BOOKING'] || 0);
  const state = ruleOff ? 'Accumulation open' : open ? 'Accumulation gate open' : 'Accumulation gate closed';
  const sub = open || ruleOff ? 'New accumulate calls are allowed today.' : 'No new accumulate calls until Nifty 500 is above its 50- and 200-day averages with at least 45% of stocks above their 50-day.';
  return `<div class="gate ${open || ruleOff ? '' : 'closed'}" role="status">
    <div class="state">${esc(state)}</div>
    <div class="why"><div>${esc(R.label || '')}${R.guidance ? '. ' + esc(R.guidance) : ''}</div><div>${esc(sub)} ${esc((R.why || []).slice(0, 2).join('. '))}</div></div>
    <div class="counts"><div><b>${acc}</b><span>Accumulate</span></div><div><b>${early}</b><span>Early starters</span></div><div><b>${exit}</b><span>Sell or trim</span></div></div>
  </div>`;
}

function alertFeed(limit = 60) {
  const a = (D.alerts || []).slice(0, limit);
  if (!a.length) {
    const ph = D.live && D.live.phase;
    return `<p class="empty">${ph === 'open' ? 'No alerts yet today. The monitor checks every minute.' : 'No alerts yet. The monitor checks watchlist prices every minute from 9:15 to 15:30 IST and logs every zone entry, breakout, volume spike and exit trigger here.'}</p>`;
  }
  return `<ul class="feed">${a.map(x => `<li class="sev${x.sev}" data-t="${esc(x.t)}"><time>${esc(new Date(x.ts * 1000).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false }))}</time>
    <div><b>${esc(x.t.replace(/\.NS$/, ''))}</b> <span class="k">${esc(x.kind)}</span><div class="msg">${esc(x.msg)}</div></div></li>`).join('')}</ul>`;
}

function fiiBlock() {
  const fd = ((D.regime && D.regime.fii_dii) || []).slice(-10);
  const poi = (D.regime && D.regime.participant_oi) || {};
  const io = (D.regime && D.regime.index_oi) || {};
  if (!fd.length && !poi.FII) return '<p class="empty">FII / DII data arrives with the first evening scan.</p>';
  const mx = Math.max(1, ...fd.flatMap(x => [Math.abs(x.FII || 0), Math.abs(x.DII || 0)]));
  const row = (lab, v) => `<span class="muted">${esc(lab)}</span><div class="fb"><i style="left:${v >= 0 ? 50 : 50 - Math.abs(v) / mx * 50}%;width:${Math.abs(v) / mx * 50}%;background:${v >= 0 ? 'var(--up)' : 'var(--down)'}"></i></div><span class="num ${cls(v)}">${cr(v)}</span>`;
  const last = fd[fd.length - 1] || {};
  const f5 = fd.slice(-5).reduce((s, x) => s + (x.FII || 0), 0), d5 = fd.slice(-5).reduce((s, x) => s + (x.DII || 0), 0);
  return `<div class="flowbars">${last.date ? row('FII ' + last.date.slice(5), last.FII) + row('DII ' + last.date.slice(5), last.DII) : ''}${fd.length >= 2 ? row('FII 5d', f5) + row('DII 5d', d5) : ''}</div>
    <dl class="kv" style="margin-top:12px">
      ${poi.FII ? `<dt>FII index futures long</dt><dd>${pp(poi.FII.idx_fut_long_pct)}${fin(poi.FII.idx_fut_long_pct_5d_ago) ? ` <span class="${cls(poi.FII.idx_fut_long_pct - poi.FII.idx_fut_long_pct_5d_ago)}">(${pct(poi.FII.idx_fut_long_pct - poi.FII.idx_fut_long_pct_5d_ago, 1)} in 5d)</span>` : ''}</dd>` : ''}
      ${poi.CLIENT ? `<dt>Retail index futures long</dt><dd>${pp(poi.CLIENT.idx_fut_long_pct)}</dd>` : ''}
      ${io.NIFTY ? `<dt>Nifty options PCR (OI)</dt><dd>${n(io.NIFTY.pcr, 2)}</dd>` : ''}
      ${io.BANKNIFTY ? `<dt>Bank Nifty PCR (OI)</dt><dd>${n(io.BANKNIFTY.pcr, 2)}</dd>` : ''}
    </dl>`;
}

function renderDesk() {
  const el = $('#tab-desk');
  const accRows = D.rows.filter(r => r.dec === 'STRONG ACCUMULATE' || r.dec === 'ACCUMULATE').sort((a, b) => b.score - a.score);
  const exitRows = D.rows.filter(r => r.dec === 'SELL / EXIT' || r.dec === 'PARTIAL PROFIT BOOKING' || (r.exb === 'EXIT' && r.acc >= 45)).sort((a, b) => (b.exr || 0) - (a.exr || 0)).slice(0, 25);
  const waitRows = D.rows.filter(r => r.dec === 'WAIT FOR BETTER ENTRY').sort((a, b) => b.score - a.score).slice(0, 25);
  const stale = staleNote();
  el.innerHTML = `${stale}${gateBand()}
    <div class="grid desk">
      <div class="stack">
        <div class="panel"><div class="ph"><h2>Accumulate now</h2><span class="sub">${accRows.length} stocks · ranked by score · scan as of ${esc(D.meta && D.meta.asof_bar)}</span></div><div id="d-acc"></div></div>
        <div class="panel"><div class="ph"><h2>Waiting for a better entry</h2><span class="sub">Accumulation present; price, downside or the regime gate not ready</span></div><div id="d-wait"></div></div>
        <div class="panel"><div class="ph"><h2>Sell, trim or exit watch</h2><span class="sub">Distribution or ML exit trigger</span></div><div id="d-exit"></div></div>
      </div>
      <div class="stack side">
        <div class="panel"><div class="ph"><h2>Live alerts</h2><span class="sub">${(D.alerts || []).length} today</span></div>${alertFeed()}</div>
        <div class="panel"><div class="ph"><h2>Institutional flows</h2><span class="sub">NSE provisional, ₹ crore</span></div>${fiiBlock()}</div>
      </div>
    </div>`;
  table($('#d-acc'), [COL.t, COL.dec, COL.px, COL.c1, COL.zone, COL.t1, COL.rr, COL.pdd, COL.flow], accRows,
    { onRow: openDetail, limit: 40, empty: D.regime && !D.regime.gate_ok ? 'The regime gate is closed, so there are no new accumulate calls today. Early starters and waiting names are listed below.' : 'No stock meets every accumulate condition today.' });
  table($('#d-wait'), [COL.t, COL.px, COL.c1, COL.zone, COL.acc, COL.flow, COL.oib], waitRows, { onRow: openDetail, limit: 25, empty: 'No stocks are waiting on entry conditions today.' });
  table($('#d-exit'), [COL.t, COL.dec, COL.px, COL.c1, COL.exb, COL.ph, COL.oib], exitRows, { onRow: openDetail, limit: 25, empty: 'Nothing on the sell or exit list today.' });
  $$('.feed li', el).forEach(li => li.onclick = () => { const r = D.by[li.dataset.t.replace(/\.NS$/, '')]; if (r) openDetail(r); });
  rendered.desk = true;
}

function staleNote() {
  if (!D.meta) return '';
  const age = (Date.now() - Date.parse(D.meta.generated_utc)) / 36e5;
  return age > 40 ? `<div class="banner">The last full scan finished ${Math.round(age)} hours ago (${esc(D.meta.generated_ist)}). Live prices and alerts are still current.</div>` : '';
}

// ---------------- SCANNER
const S = { q: '', view: 'all', sec: '', sz: '', fno: false, minFlow: 0 };
function renderScanner() {
  const el = $('#tab-scanner');
  const secs = [...new Set(D.rows.map(r => r.sec))].sort();
  const sizes = ['Large', 'Mid', 'Small', 'Micro', 'Unlisted in indices'];
  const views = [['all', 'All'], ['acc', 'Accumulate'], ['early', 'Early'], ['wait', 'Waiting'], ['flow', 'Flow ≥ 25'], ['exit', 'Exit / trim']];
  el.innerHTML = `<div class="panel"><div class="ph"><h2>NSE scanner</h2><span class="sub">${n(D.rows.length)} liquid NSE stocks (price ≥ ₹20, median turnover ≥ ₹3 cr) · select a row for the full research view</span></div>
    <div class="filters">
      <input type="search" id="f-q" placeholder="Symbol or company" value="${esc(S.q)}" aria-label="Search">
      <div class="seg" role="group" aria-label="View">${views.map(([k, l]) => `<button type="button" data-v="${k}" aria-pressed="${S.view === k}">${l}</button>`).join('')}</div>
      <select id="f-sec" aria-label="Sector"><option value="">All sectors</option>${secs.map(s => `<option ${S.sec === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
      <select id="f-sz" aria-label="Size"><option value="">All sizes</option>${sizes.map(s => `<option ${S.sz === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
      <label><input type="checkbox" id="f-fno" ${S.fno ? 'checked' : ''}> F&amp;O stocks only</label>
    </div><div id="s-tab"></div></div>`;
  const draw = () => {
    const q = S.q.trim().toUpperCase();
    const rs = D.rows.filter(r => (!q || r.t.includes(q) || (r.n || '').toUpperCase().includes(q)) && (!S.sec || r.sec === S.sec) && (!S.sz || r.sz === S.sz) && (!S.fno || r.fno)
      && (S.view === 'all' || (S.view === 'acc' && /ACCUMULATE/.test(r.dec) && r.dec !== 'DO NOT ACCUMULATE' && r.tier !== 'EARLY') || (S.view === 'early' && (r.tier === 'EARLY' || (r.early || []).length))
        || (S.view === 'wait' && r.dec === 'WAIT FOR BETTER ENTRY') || (S.view === 'flow' && r.flow >= 25) || (S.view === 'exit' && (/SELL|PARTIAL/.test(r.dec) || r.exb === 'EXIT'))));
    table($('#s-tab'), [COL.t, COL.dec, COL.px, COL.c1, COL.c5, COL.acc, COL.flow, COL.dp, COL.oib, COL.rr, COL.pdd, COL.ph, COL.sp], rs,
      { sort: 'dec', onRow: openDetail, empty: 'No stock matches these filters. Clear the search or pick All.' });
  };
  $('#f-q').oninput = e => { S.q = e.target.value; draw(); };
  $('#f-sec').onchange = e => { S.sec = e.target.value; draw(); };
  $('#f-sz').onchange = e => { S.sz = e.target.value; draw(); };
  $('#f-fno').onchange = e => { S.fno = e.target.checked; draw(); };
  $$('.seg button', el).forEach(b => b.onclick = () => { S.view = b.dataset.v; $$('.seg button', el).forEach(x => x.setAttribute('aria-pressed', x === b)); draw(); });
  draw();
  rendered.scanner = true;
}

// ---------------- FLOWS
function renderFlows() {
  const el = $('#tab-flows'), F = D.flows || {};
  const st = F.status || {};
  const groups = ['Long buildup', 'Short covering', 'Short buildup', 'Long unwinding'];
  el.innerHTML = `<div class="grid two">
      <div class="panel"><div class="ph"><h2>FII / DII cash flows</h2><span class="sub">${((D.regime && D.regime.fii_dii) || []).length} sessions collected so far</span></div>${fiiBlock()}<div id="fii-hist" style="margin-top:14px"></div></div>
      <div class="panel"><div class="ph"><h2>Derivatives positioning</h2><span class="sub">Participant-wise index futures, long share of contracts</span></div><div id="poi"></div></div>
    </div>
    <div class="panel" style="margin-top:16px"><div class="ph"><h2>Bulk and block deals</h2><span class="sub">Last 10 sessions · HFT and prop-desk churn removed · ${esc(st.deals && st.deals.status || '')}</span></div>
      <div class="filters"><label><input type="checkbox" id="fl-inst" checked> Institutions only</label></div><div id="fl-deals"></div></div>
    <div class="grid two" style="margin-top:16px">
      <div class="panel"><div class="ph"><h2>Promoter and insider trades</h2><span class="sub">SEBI PIT market trades, 90 days</span></div><div id="fl-ins"></div></div>
      <div class="panel"><div class="ph"><h2>Substantial acquisitions</h2><span class="sub">SAST Regulation 29, 60 days</span></div><div id="fl-sast"></div></div>
    </div>
    <div class="panel" style="margin-top:16px"><div class="ph"><h2>Futures open-interest buildup</h2><span class="sub">Stock futures, 5 sessions</span></div>
      <div class="seg" role="group" aria-label="Buildup type">${groups.map((g, i) => `<button type="button" data-g="${g}" aria-pressed="${i === 0}">${g}</button>`).join('')}</div><div id="fl-oi" style="margin-top:10px"></div></div>`;
  const go = t => { const r = D.by[t]; if (r) openDetail(r); };
  const deals = () => table($('#fl-deals'), [
    { k: 'date', h: 'Date' }, { k: 't', h: 'Stock', t: 1, f: r => esc(r.t) }, { k: 'client', h: 'Client' },
    { k: 'side', h: 'Side', f: r => `<span class="${r.side === 'B' ? 'up' : 'down'}">${r.side === 'B' ? 'Buy' : 'Sell'}</span>` },
    { k: 'qty', h: 'Quantity', num: 1, f: r => n(r.qty) }, { k: 'price', h: 'Price', num: 1, f: r => inr(r.price) },
    { k: 'val_cr', h: 'Value', num: 1, f: r => fin(r.val_cr) ? '₹' + n(r.val_cr, 1) + ' cr' : '–' }, { k: 'kind', h: 'Type', m: 1 }],
    (F.deals || []).filter(r => !$('#fl-inst').checked || r.inst), { sort: 'date', onRow: r => go(r.t), empty: 'No institutional bulk or block deals in the last 10 sessions.' });
  deals(); $('#fl-inst').onchange = deals;
  table($('#fl-ins'), [{ k: 'date', h: 'Date' }, { k: 't', h: 'Stock', t: 1, f: r => esc(r.t) }, { k: 'who', h: 'Person', f: r => `${esc(r.who)}<div class="muted">${esc(r.cat)}</div>` },
    { k: 'side', h: 'Side', f: r => `<span class="${r.side === 'BUY' ? 'up' : 'down'}">${esc(r.side)}</span>` }, { k: 'val_cr', h: 'Value', num: 1, f: r => fin(r.val_cr) ? '₹' + n(r.val_cr, 2) + ' cr' : '–' }],
    F.insider || [], { sort: 'date', onRow: r => go(r.t), limit: 60, empty: st.insider && st.insider.status === 'failed' ? 'NSE did not return insider data this run. It will retry on the next scan.' : 'No promoter or insider market trades in 90 days.' });
  table($('#fl-sast'), [{ k: 'date', h: 'Date' }, { k: 't', h: 'Stock', t: 1, f: r => esc(r.t) }, { k: 'acquirer', h: 'Acquirer' }, { k: 'type', h: 'Type' },
    { k: 'after_pct', h: 'Holding after', num: 1, f: r => fin(r.after_pct) ? n(r.after_pct, 2) + '%' : '–' }],
    F.sast || [], { onRow: r => go(r.t), limit: 60, empty: st.sast && st.sast.status === 'failed' ? 'NSE did not return SAST data this run.' : 'No substantial acquisitions in 60 days.' });
  const oi = g => table($('#fl-oi'), [{ k: 't', h: 'Stock', t: 1, f: r => esc(r.t) }, { k: 'oi5', h: 'OI 5d', num: 1, f: r => pct(r.oi5) }, { k: 'px5', h: 'Price 5d', num: 1, f: r => `<span class="${cls(r.px5)}">${pct(r.px5)}</span>` },
    { k: 'b1', h: 'Today', f: r => esc(r.b1 || '–') }, { k: 'pcr', h: 'PCR', num: 1, f: r => n(r.pcr, 2) },
    { k: 'acc', h: 'Accum.', num: 1, f: r => D.by[r.t] ? n(D.by[r.t].acc) : '–', sv: r => D.by[r.t] && D.by[r.t].acc }],
    (F.oi || []).filter(r => r.b === g), { sort: 'oi5', onRow: r => go(r.t), limit: 60, empty: 'No stocks in this bucket.' });
  oi(groups[0]);
  $$('#tab-flows .seg button').forEach(b => b.onclick = () => { $$('#tab-flows .seg button').forEach(x => x.setAttribute('aria-pressed', x === b)); oi(b.dataset.g); });
  const poi = (D.regime && D.regime.participant_oi) || {};
  $('#poi').innerHTML = Object.keys(poi).length ? `<table><thead><tr><th>Participant</th><th class="num">Index fut. long</th><th class="num">5 days ago</th><th class="num">Stock fut. long</th></tr></thead><tbody>
    ${['FII', 'DII', 'PRO', 'CLIENT'].filter(k => poi[k]).map(k => `<tr><td class="t">${{ FII: 'FII / FPI', DII: 'DII', PRO: 'Proprietary', CLIENT: 'Retail / clients' }[k]}</td><td class="num">${pp(poi[k].idx_fut_long_pct)}</td><td class="num muted">${pp(poi[k].idx_fut_long_pct_5d_ago)}</td><td class="num">${pp(poi[k].stk_fut_long_pct)}</td></tr>`).join('')}</tbody></table>
    <p class="note">Above 50% means more long than short index-futures contracts. FII positioning tends to lead Nifty swings; retail usually sits on the other side.</p>` : '<p class="empty">Participant OI arrives with the evening scan.</p>';
  const fd = (D.regime && D.regime.fii_dii) || [];
  if (fd.length >= 5) {
    const mx = Math.max(1, ...fd.map(x => Math.max(Math.abs(x.FII || 0), Math.abs(x.DII || 0))));
    const w = 100 / fd.length;
    $('#fii-hist').innerHTML = `<svg viewBox="0 0 100 40" preserveAspectRatio="none" style="width:100%;height:120px" role="img" aria-label="FII (saffron) and DII (ink) daily net flows">
      <line x1="0" x2="100" y1="20" y2="20" stroke="var(--line)" stroke-width=".3"/>
      ${fd.map((x, i) => { const f = (x.FII || 0) / mx * 19, d = (x.DII || 0) / mx * 19; return `<rect x="${i * w + w * .1}" width="${w * .38}" y="${f >= 0 ? 20 - f : 20}" height="${Math.abs(f)}" fill="var(--saffron)"/><rect x="${i * w + w * .5}" width="${w * .38}" y="${d >= 0 ? 20 - d : 20}" height="${Math.abs(d)}" fill="var(--ink)" opacity=".75"/>`; }).join('')}</svg>
      <p class="note">Saffron bars: FII. Ink bars: DII. Daily net, ${esc(fd[0].date)} to ${esc(fd[fd.length - 1].date)}.</p>`;
  }
  rendered.flows = true;
}

// ---------------- EARLY
function renderEarly() {
  const el = $('#tab-early'), E = D.early || {};
  const T = E.text || {};
  const rows = D.rows.filter(r => (r.early || []).length && r.ph !== 0 && r.ph !== 1).sort((a, b) => (b.tier === 'EARLY') - (a.tier === 'EARLY') || b.score - a.score);
  el.innerHTML = `<div class="panel"><div class="ph"><h2>Early accumulation</h2><span class="sub">Footprints before the breakout. Starter tranche only, sized by ML downside</span></div>
      <p class="note">A stock becomes an early starter when a fresh early pattern fires and every hard gate passes: ML downside, upside of at least 2:1, no distribution, regime not risk-off, and promoter pledge under 20%.</p><div id="e-tab"></div></div>
    <div class="panel" style="margin-top:16px"><div class="ph"><h2>Industry groups turning up</h2><span class="sub">Equal-weight NSE industry groups vs Nifty 500</span></div><div id="e-grp"></div></div>`;
  table($('#e-tab'), [COL.t, COL.dec, COL.px, COL.c1, { k: 'early', h: 'Early signals', f: r => (r.early || []).map(k => `<div>${esc(T[k] || k)}</div>`).join(''), sv: r => (r.early || []).length },
    COL.zone, COL.rr, { k: 'pd10_20', h: 'P(−10%, 20d)', num: 1, f: r => pp(r.pd10_20) }, { k: 'size', h: 'Size', num: 1, f: r => fin(r.size) ? r.size.toFixed(2) + '×' : '–' }],
    rows, { onRow: openDetail, empty: 'No early-tier patterns in the last 10 sessions.' });
  table($('#e-grp'), [{ k: 'group', h: 'Industry', t: 1 }, { k: 'n', h: 'Stocks', num: 1 },
    { k: 'rs20', h: 'RS 20d', num: 1, f: r => `<span class="${cls(r.rs20)}">${pct(r.rs20)}</span>` }, { k: 'rs63', h: 'RS 63d', num: 1, f: r => `<span class="${cls(r.rs63)}">${pct(r.rs63)}</span>` },
    { k: 'turning', h: 'Turning', f: r => r.turning ? `<span class="pill p-acc">Turning${fin(r.days_since_turn) ? ' · ' + r.days_since_turn + 'd' : ''}</span>` : '<span class="muted">No</span>', sv: r => r.turning ? 1 : 0 },
    { k: 'members_near_lows', h: 'Members nearest their lows', f: r => (r.members_near_lows || []).slice(0, 4).map(m => esc(m.t.replace(/\.NS$/, ''))).join(', ') }],
    E.groups || [], { sort: 'turning', onRow: g => { S.sec = g.group; S.view = 'all'; show('scanner'); } });
  rendered.early = true;
}

// ---------------- SECTORS
function renderSectors() {
  const el = $('#tab-sectors');
  el.innerHTML = `<div class="panel"><div class="ph"><h2>Sectors</h2><span class="sub">NSE industry classification · select a row to filter the scanner</span></div><div id="sec-tab"></div></div>`;
  table($('#sec-tab'), [{ k: 'sector', h: 'Sector', t: 1 }, { k: 'n', h: 'Stocks', num: 1 }, { k: 'n_acc', h: 'Accumulate calls', num: 1 },
    { k: 'acc_avg', h: 'Avg accum.', num: 1, f: r => bar(r.acc_avg) }, { k: 'flow_avg', h: 'Avg flow', num: 1, f: r => bar(r.flow_avg, 1) },
    { k: 'pct_acc', h: 'In accumulation', num: 1, f: r => pp(r.pct_acc) }, { k: 'pct_dist', h: 'In distribution', num: 1, f: r => pp(r.pct_dist) },
    { k: 'above50', h: 'Above 50-DMA', num: 1, f: r => pp(r.above50) }, { k: 'deliv_med', h: 'Median delivery', num: 1, m: 1, f: r => fin(r.deliv_med) ? n(r.deliv_med) + '%' : '–' },
    { k: 'c5_med', h: '5d median', num: 1, f: r => `<span class="${cls(r.c5_med)}">${pct(r.c5_med)}</span>` }, { k: 'r63_med', h: '3m median', num: 1, m: 1, f: r => `<span class="${cls(r.r63_med)}">${pct(r.r63_med)}</span>` }],
    D.sectors, { sort: 'acc_avg', onRow: r => { S.sec = r.sector; S.view = 'all'; show('scanner'); } });
  rendered.sectors = true;
}

// ---------------- METHOD + STATUS
async function renderMethod() {
  const el = $('#tab-method'), M = D.meta || {};
  let rl = null; try { rl = await j('data/runlog.json'); } catch (e) { /* optional */ }
  const rules = M.rules || {};
  el.innerHTML = `<div class="grid">
    <div class="panel"><div class="ph"><h2>How calls are made</h2></div>
      <dl class="kv">
        <dt>Accumulate</dt><dd>Accumulation phase, score ${esc(rules.acc_band || '55–60')}, upside to target 1 at least 2× the ML-expected drawdown, P(≥10% drawdown in 60 sessions) ≤ 50%, no distribution.</dd>
        <dt>Strong accumulate</dt><dd>All of the above, plus P(−10%, 60d) ≤ 35%, smart-money flow score ≥ 25 and upside ≥ 2.5:1.</dd>
        <dt>Regime gate</dt><dd>${rules.regime_gate === false ? 'Off for this run.' : 'New accumulate calls only when Nifty 500 is above its 50- and 200-day averages and at least 45% of liquid stocks are above their 50-day.'}</dd>
        <dt>Early starter</dt><dd>A fresh early pattern with every hard gate passing. Buy a 25% starter, ladder into the zone, and add the rest on a close above the breakout.</dd>
        <dt>No stop losses</dt><dd>Downside is managed with calibrated ML drawdown probabilities. Exit on a distribution signal or when the exit-risk model triggers.</dd>
        <dt>Flow score</dt><dd>0–100 from NSE footprints: delivery % vs its 20-day average, institutional bulk and block deals (HFT churn removed), promoter and insider market trades, SAST acquisitions, promoter holding and pledge changes, futures OI buildup, and absorption volume.</dd>
      </dl>
      <p class="note">${esc(M.disclaimer || '')}</p></div>
    <div class="panel"><div class="ph"><h2>Data and run status</h2><span class="sub">Scan ${esc(M.generated_ist || '')} · ${esc(M.mode || '')}</span></div>
      <div class="tw"><table><thead><tr><th>Source</th><th>Used for</th><th>Freshness</th><th>Status</th></tr></thead><tbody>
      ${(M.sources || []).map(s => `<tr><td class="t">${esc(s.source)}</td><td>${esc(s.use)}</td><td class="muted">${esc(s.freshness || '')}</td><td><span class="pill ${/ok/.test(s.status || '') ? 'p-acc' : /fail/.test(s.status || '') ? 'p-dist' : 'p-wait'}">${esc(s.status || '–')}</span></td></tr>`).join('')}
      </tbody></table></div>
      ${rl ? `<h3 style="margin-top:16px">Last run</h3><ul class="ev">${rl.steps.filter(s => !/backtest|rule_set/.test(s.step)).map(s => `<li><span class="pill ${s.status === 'ok' ? 'p-acc' : s.status === 'failed' ? 'p-dist' : 'p-wait'}">${esc(s.status)}</span> ${esc(s.step.replace(/_/g, ' '))} <span class="muted">${esc((s.detail || '').slice(0, 160))}</span></li>`).join('')}</ul>` : ''}
      <dl class="kv" style="margin-top:12px"><dt>Universe</dt><dd>${n(M.universe && M.universe.discovered)} NSE listings, ${n(M.universe && M.universe.passed)} liquid</dd>
      <dt>Full scan</dt><dd>Every weekday at 20:00 IST, after NSE publishes delivery and F&amp;O files</dd><dt>Late refresh</dt><dd>23:00 IST, to catch late NSE files</dd>
      <dt>Live monitor</dt><dd>Every minute 9:15–15:30 IST, every 30 minutes otherwise</dd></dl></div></div>`;
  rendered.method = true;
}

// ---------------- DETAIL DRAWER
let chart = null, dchart = null, lastFocus = null;
async function openDetail(r) {
  lastFocus = document.activeElement;
  const dr = $('#drawer'), body = $('#dr-body');
  dr.hidden = false; document.body.style.overflow = 'hidden';
  body.innerHTML = `<p class="empty">Loading ${esc(r.t)}…</p>`;
  $('#dr-close').focus();
  let d;
  try { d = await j(`data/detail/${encodeURIComponent(r.t)}.json`); } catch (e) { body.innerHTML = `<p class="empty">Could not load ${esc(r.t)}. It may have dropped out of the liquid universe.</p>`; return; }
  const L = d.levels, R = d.row, ml = d.ml || {};
  const live = fin(r.lpx) ? `<span class="pill p-live">Live ${inr(r.lpx)} ${pct(r.lc1)}</span>` : '';
  body.innerHTML = `<div class="dh"><h2 id="dr-title">${esc(d.t)}</h2><span class="sub">${esc(d.name)} · ${esc(d.sector)} · ${esc(d.size)}</span>${pill(R.dec, R.tier)} ${live}</div>
    <div class="panel"><div id="ch" class="chart"></div><div id="dch" class="dchart"></div><p class="note">Candles with 50/200-day averages. Green band: accumulate zone. Dashed: breakout and target 1. Lower panel: delivery % (last 30 sessions).</p></div>
    <div class="panel" style="margin-top:14px"><div class="ph"><h3>Levels</h3><span class="sub">Zone from ${esc(L.zone_source)}</span></div>
      <div class="levels">
        <div><span>Close</span><b>${inr(L.price)}</b></div><div><span>Accumulate zone</span><b>${n(L.zone[0], 1)}–${n(L.zone[1], 1)}</b></div>
        <div><span>Second zone</span><b>${n(L.secondary[0], 1)}–${n(L.secondary[1], 1)}</b></div><div><span>Breakout</span><b>${n(L.breakout, 1)}</b></div>
        <div><span>Target 1</span><b>${n(L.t1, 1)}</b></div><div><span>Target 2</span><b>${n(L.t2, 1)}</b></div>
        <div><span>Support (40d / 52w)</span><b>${n(L.support[0], 1)} / ${n(L.support[1], 1)}</b></div>
        <div><span>ML expected 60d low</span><b>${n(L.ml_expected_low_60d, 1)}</b></div>
        <div><span>Upside vs ML down</span><b>${fin(L.rr_now) ? L.rr_now.toFixed(1) + ':1' : '–'}</b></div>
        <div><span>P(−10%) 20d / 60d</span><b>${pp(ml.p10_20)} / ${pp(ml.p10_60)}</b></div>
        <div><span>Accumulation / distribution</span><b>${n(R.acc)} / ${n(R.dist)}</b></div><div><span>Flow score</span><b>${n(R.flow)}</b></div>
      </div><p class="note" style="margin-top:10px">${esc(d.risk_rule)}</p></div>
    <div class="grid two" style="margin-top:14px">
      <div class="panel"><h3>Why</h3><ul class="ev">${(d.reasons || []).map(x => `<li>${esc(x)}</li>`).join('') || '<li class="muted">No strong accumulation components.</li>'}</ul>
        ${(d.early_signals || []).length ? `<h3 style="margin-top:12px">Early signals</h3><ul class="ev">${d.early_signals.map(x => `<li>${esc(x.text)} <span class="muted">${esc(x.date || '')} · ${esc(x.source || '')}</span></li>`).join('')}</ul>` : ''}
        ${(d.leader_signals || []).length ? `<h3 style="margin-top:12px">Leader setups</h3><ul class="ev">${d.leader_signals.map(x => `<li>${esc(x.text)} <span class="muted">${esc(x.date)}</span></li>`).join('')}</ul>` : ''}</div>
      <div class="panel"><h3>Gates</h3><ul class="ev gates">${(d.gates || []).map(g => `<li class="${g.ok === true ? 'ok' : g.ok === false ? 'no' : ''}">${esc(g.k)} <span class="muted">${esc(g.v)}${g.hard ? '' : ' (soft)'}</span></li>`).join('')}</ul>
        ${d.tranche && d.tranche.legs ? `<h3 style="margin-top:12px">Entry plan</h3><ul class="ev">${d.tranche.legs.map(x => `<li>${esc(x.leg)}: ${x.pct}% · ${esc(x.type)} <span class="pts">${inr(x.px)}</span></li>`).join('')}</ul><p class="note">${esc(d.tranche.note || '')}</p>` : ''}</div>
    </div>
    <div class="panel" style="margin-top:14px"><div class="ph"><h3>Smart-money evidence</h3><span class="sub">Points feed the flow score</span></div>
      <ul class="ev">${(d.flow_evidence || []).map(e => `<li><b>${esc(e.type)}</b> <span class="pts ${cls(e.points)}">${e.points > 0 ? '+' : ''}${n(e.points)}</span><div>${esc(e.text)}</div><div class="muted">${esc(e.source)}${e.date ? ' · ' + esc(e.date) : ''} · ${esc(e.delay)}</div></li>`).join('') || '<li class="muted">No NSE flow footprints for this stock.</li>'}</ul></div>
    ${(d.deals || []).length ? `<div class="panel" style="margin-top:14px"><h3>Bulk and block deals</h3><div id="dd"></div></div>` : ''}
    ${(d.insider || []).length ? `<div class="panel" style="margin-top:14px"><h3>Promoter and insider trades</h3><div id="di"></div></div>` : ''}
    ${d.holding ? `<div class="panel" style="margin-top:14px"><h3>Promoter holding and pledge</h3><dl class="kv"><dt>Promoter holding</dt><dd>${n(d.holding.promoter_pct, 2)}% <span class="${cls(d.holding.promoter_chg)}">${fin(d.holding.promoter_chg) ? (d.holding.promoter_chg > 0 ? '+' : '') + d.holding.promoter_chg.toFixed(2) + ' pp q/q' : ''}</span></dd>
      <dt>Pledged (of promoter shares)</dt><dd>${fin(d.holding.pledged_pct) ? n(d.holding.pledged_pct, 1) + '%' : '–'} <span class="${cls(-(d.holding.pledge_chg || 0))}">${fin(d.holding.pledge_chg) ? (d.holding.pledge_chg > 0 ? '+' : '') + d.holding.pledge_chg.toFixed(1) + ' pp' : ''}</span></dd></dl></div>` : ''}
    ${d.fno ? `<div class="panel" style="margin-top:14px"><h3>F&amp;O</h3><dl class="kv"><dt>Futures OI, 5 days</dt><dd>${pct(d.fno.oi_chg5)} with price ${pct(d.fno.px_chg5)} · ${esc(d.fno.buildup || 'no clear buildup')}</dd><dt>Today</dt><dd>OI ${pct(d.fno.oi_chg1)}, price ${pct(d.fno.px_chg1)} · ${esc(d.fno.buildup1d || '–')}</dd><dt>Put/call ratio (OI)</dt><dd>${n(d.fno.pcr, 2)}</dd></dl></div>` : ''}`;
  if (d.deals && d.deals.length) table($('#dd'), [{ k: 'date', h: 'Date' }, { k: 'client', h: 'Client', f: x => esc(x.client) + (x.prop ? ' <span class="muted">(prop/HFT)</span>' : '') },
    { k: 'side', h: 'Side', f: x => `<span class="${x.side === 'B' ? 'up' : 'down'}">${x.side === 'B' ? 'Buy' : 'Sell'}</span>` }, { k: 'qty', h: 'Qty', num: 1, f: x => n(x.qty) }, { k: 'price', h: 'Price', num: 1, f: x => inr(x.price) }, { k: 'kind', h: 'Type' }], d.deals, {});
  if (d.insider && d.insider.length) table($('#di'), [{ k: 'date', h: 'Date' }, { k: 'who', h: 'Person', f: x => `${esc(x.who)} <span class="muted">${esc(x.cat)}</span>` }, { k: 'type', h: 'Type' }, { k: 'mode', h: 'Mode', m: 1 }, { k: 'val', h: 'Value', num: 1, f: x => fin(x.val) ? '₹' + n(x.val / 1e7, 2) + ' cr' : '–' }], d.insider, {});
  drawChart(d);
}

function cssVar(k) { return getComputedStyle(document.documentElement).getPropertyValue(k).trim(); }
function drawChart(d) {
  if (!window.LightweightCharts) return;
  if (chart) { chart.remove(); chart = null; }
  if (dchart) { dchart.remove(); dchart = null; }
  const el = $('#ch');
  const base = { layout: { background: { color: 'transparent' }, textColor: cssVar('--slate'), fontFamily: 'Barlow Semi Condensed' },
    grid: { vertLines: { color: cssVar('--line') }, horzLines: { color: cssVar('--line') } }, rightPriceScale: { borderColor: cssVar('--line') },
    timeScale: { borderColor: cssVar('--line') }, handleScroll: true, handleScale: true };
  chart = LightweightCharts.createChart(el, { ...base, width: el.clientWidth, height: el.clientHeight });
  const up = cssVar('--up'), dn = cssVar('--down');
  const cs = chart.addCandlestickSeries({ upColor: up, downColor: dn, borderVisible: false, wickUpColor: up, wickDownColor: dn });
  const bars = d.bars.filter(b => b[4] != null);
  cs.setData(bars.map(b => ({ time: b[0], open: b[1], high: b[2], low: b[3], close: b[4] })));
  const line = (arr, color) => { const s = chart.addLineSeries({ color, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
    s.setData(d.bars.map((b, i) => arr[i] == null ? null : { time: b[0], value: arr[i] }).filter(Boolean)); };
  line(d.sma50, cssVar('--saffron')); line(d.sma200, cssVar('--ink'));
  const L = d.levels;
  [[L.zone[0], up, 0, 'Zone'], [L.zone[1], up, 0, ''], [L.breakout, cssVar('--slate'), 2, 'Breakout'], [L.t1, up, 2, 'T1']].forEach(([p, c, st, t]) => {
    if (fin(p)) cs.createPriceLine({ price: p, color: c, lineWidth: 1, lineStyle: st, axisLabelVisible: !!t, title: t });
  });
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, bars.length - 130), to: bars.length + 3 });
  const de = $('#dch');
  if (d.delivery_series && d.delivery_dates) {
    dchart = LightweightCharts.createChart(de, { ...base, width: de.clientWidth, height: de.clientHeight, timeScale: { visible: false } });
    const hs = dchart.addHistogramSeries({ color: cssVar('--saffron'), priceFormat: { type: 'custom', formatter: v => v.toFixed(0) + '%' } });
    hs.setData(d.delivery_dates.map((t, i) => d.delivery_series[i] == null ? null : { time: t, value: d.delivery_series[i] }).filter(Boolean));
  } else de.innerHTML = '<p class="note">Delivery data not available for this stock.</p>';
}
function closeDrawer() {
  $('#drawer').hidden = true; document.body.style.overflow = '';
  if (chart) { chart.remove(); chart = null; } if (dchart) { dchart.remove(); dchart = null; }
  if (lastFocus) lastFocus.focus();
}
$('#dr-close').onclick = closeDrawer;
$('#drawer').onclick = e => { if (e.target.id === 'drawer') closeDrawer(); };
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('#drawer').hidden) closeDrawer(); });
window.addEventListener('resize', () => { if (chart) chart.applyOptions({ width: $('#ch').clientWidth }); if (dchart) dchart.applyOptions({ width: $('#dch').clientWidth }); });

// ---------------- tabs
const RENDER = { desk: renderDesk, scanner: renderScanner, flows: renderFlows, early: renderEarly, sectors: renderSectors, method: renderMethod };
function show(t) {
  cur = t;
  $$('.tabs button').forEach(b => b.setAttribute('aria-selected', b.dataset.tab === t));
  $$('.tab').forEach(s => s.hidden = s.id !== 'tab-' + t);
  if (t === 'scanner' || !rendered[t]) RENDER[t]();
  history.replaceState(null, '', '#' + t);
  window.scrollTo(0, 0);
}
$$('.tabs button').forEach(b => b.onclick = () => show(b.dataset.tab));

(async function init() {
  try { await loadAll(); } catch (e) {
    $('#tab-desk').innerHTML = `<div class="banner">The first scan has not been published yet, or the data could not be loaded (${esc(e.message)}). The scan runs every weekday at 20:00 IST.</div>`;
  }
  renderTape(); renderClock();
  const h = location.hash.slice(1);
  show(RENDER[h] ? h : 'desk');
  pollLive();
  setInterval(pollLive, 30000);
  setInterval(async () => { // pick up a new scan publish without a reload
    try { const m = await fetch('data/meta.json?t=' + Date.now(), { cache: 'no-store' }).then(r => r.json());
      if (m.generated_utc !== D.ver) { await loadAll(); renderTape(); show(cur); } } catch (e) { /* ignore */ }
  }, 300000);
})();
