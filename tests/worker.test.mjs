// node tests/worker.test.mjs  - exercises the Worker with an in-memory D1 + fake Yahoo + fake assets
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import worker from '../worker/index.js';

const kv = new Map(), alerts = new Map();
const stmt = (sql) => {
  let args = [];
  const o = {
    bind: (...a) => { args = a; return o; },
    async first() {
      if (sql.startsWith('SELECT v FROM kv WHERE k = ?')) { const r = kv.get(args[0]); return r ? { v: r.v } : null; }
      if (sql.includes("k = 'live'")) { const r = kv.get('live'); if (!r) return null; const v = JSON.parse(r.v); return { ts: r.ts, ph: v.phase, day: v.day }; }
      if (sql.includes("k = 'live_err'")) { const r = kv.get('live_err'); return r ? { v: r.v } : null; }
      if (sql.startsWith('SELECT COUNT(*)')) return { n: [...alerts.values()].filter(a => a.day === args[0]).length };
      return null;
    },
    async run() {
      if (sql.startsWith('INSERT INTO kv')) { kv.set(args[0], { v: args[1], ts: args[2] }); return { meta: { changes: 1 } }; }
      if (sql.startsWith('INSERT OR IGNORE INTO alerts')) { if (alerts.has(args[0])) return { meta: { changes: 0 } };
        alerts.set(args[0], { id: args[0], day: args[1], ts: args[2], t: args[3], kind: args[4], px: args[5], msg: args[6], sev: args[7] }); return { meta: { changes: 1 } }; }
      return { meta: { changes: 0 } };
    },
    async all() { return { results: [...alerts.values()].sort((a, b) => b.ts - a.ts) }; },
  };
  return o;
};
const DB = { prepare: stmt, async batch(list) { const out = []; for (const s of list) out.push(await s.run()); return out; } };
const watch = { asof: '2026-12-11', indices: ['^NSEI', '^INDIAVIX'], symbols: ['ABC.NS', 'XYZ.NS', 'EXT.NS'], levels: {
  ABC: { y: 'ABC.NS', dec: 'ACCUMULATE', tier: 'CONFIRMED', zl: 100, zh: 104, bo: 120, t1: 140, sup: 95, c: 106, v50: 100000, exb: null, flow: 40 },
  XYZ: { y: 'XYZ.NS', dec: 'HOLD', tier: null, zl: 50, zh: 52, bo: 60, t1: 70, sup: 48, c: 59, v50: 100000, exb: null, flow: 10 },
  EXT: { y: 'EXT.NS', dec: 'SELL / EXIT', tier: null, zl: 10, zh: 11, bo: 20, t1: 25, sup: 9, c: 12, v50: 1000, exb: 'EXIT', flow: 0 } } };
const ASSETS = { async fetch(req) { const u = new URL(req.url);
  if (u.pathname === '/data/watch.json') return new Response(JSON.stringify(watch));
  if (u.pathname === '/data/meta.json') return new Response(JSON.stringify({ generated_utc: 'x', asof_bar: '2026-12-11', mode: 'full', universe: { passed: 1500 } }));
  return new Response('<html><body>hi</body></html>', { headers: { 'Content-Type': 'text/plain' } }); } };
const when = new Date('2026-12-14T05:30:00Z'); // 11:00 IST Monday
const tsec = Math.floor(when.getTime() / 1e3) - 60;
globalThis.fetch = async (url) => {
  url = String(url);
  if (url.startsWith('https://fc.yahoo.com')) return new Response('', { headers: { 'set-cookie': 'A3=abc; Path=/' } });
  if (url.includes('getcrumb')) return new Response('crumb123');
  if (url.includes('/v7/finance/quote')) return new Response(JSON.stringify({ quoteResponse: { result: [
    { symbol: '^NSEI', regularMarketPrice: 24000, regularMarketPreviousClose: 24500, regularMarketTime: tsec, marketState: 'REGULAR' },
    { symbol: '^INDIAVIX', regularMarketPrice: 15, regularMarketPreviousClose: 13, regularMarketTime: tsec, marketState: 'REGULAR' },
    { symbol: 'ABC.NS', regularMarketPrice: 102, regularMarketPreviousClose: 106, regularMarketVolume: 90000, regularMarketTime: tsec, marketState: 'REGULAR' },
    { symbol: 'XYZ.NS', regularMarketPrice: 61, regularMarketPreviousClose: 59, regularMarketVolume: 150000, regularMarketTime: tsec, marketState: 'REGULAR' },
    { symbol: 'EXT.NS', regularMarketPrice: 11.4, regularMarketPreviousClose: 12, regularMarketVolume: 900, regularMarketTime: tsec, marketState: 'REGULAR' } ] } }));
  throw new Error('unexpected fetch ' + url);
};
const env = { DB, ASSETS, AUTH_USER: 'abhinav', AUTH_PASS_HASH: createHash('sha256').update('pw-123').digest('hex'), SESSION_KEY: 'k'.repeat(32) };
const ctx = { waitUntil: p => (ctx.p = p) };

await worker.scheduled({ scheduledTime: when.getTime() }, env, ctx); await ctx.p;
assert.ok(!kv.get('live_err'), 'cron error: ' + (kv.get('live_err') || {}).v);
const live = JSON.parse(kv.get('live').v);
assert.equal(live.phase, 'open'); assert.equal(live.n, 3);
const kinds = [...alerts.values()].map(a => `${a.t}:${a.kind}`).sort();
console.log(kinds);
assert.ok(kinds.includes('ABC.NS:Entered accumulate zone'));
assert.ok(kinds.includes('XYZ.NS:Breakout'));
assert.ok(kinds.includes('EXT.NS:Exit trigger'));
assert.ok(kinds.includes('NIFTY 50:Nifty down sharply'));
assert.ok(kinds.includes('INDIA VIX:Volatility spike'));
// dedupe: same minute again fires nothing new
const n0 = alerts.size; await worker.scheduled({ scheduledTime: when.getTime() + 60000 }, env, ctx); await ctx.p; assert.equal(alerts.size, n0);
// closed hours: 30-minute cadence, no alerts
await worker.scheduled({ scheduledTime: new Date('2026-12-14T16:00:00Z').getTime() }, env, ctx); await ctx.p;
assert.equal(JSON.parse(kv.get('live').v).phase, 'closed'); assert.equal(alerts.size, n0);
// gate
let r = await worker.fetch(new Request('https://x/data/scan.json'), env); assert.equal(r.status, 401);
r = await worker.fetch(new Request('https://x/api/live'), env); assert.equal(r.status, 401);
let fd = new FormData(); fd.set('username', 'Abhinav'); fd.set('password', 'wrong'); fd.set('next', '/');
r = await worker.fetch(new Request('https://x/__login', { method: 'POST', body: fd }), env); assert.equal(r.status, 401);
fd = new FormData(); fd.set('username', 'Abhinav'); fd.set('password', 'pw-123'); fd.set('next', '/#flows');
r = await worker.fetch(new Request('https://x/__login', { method: 'POST', body: fd }), env); assert.equal(r.status, 303);
const cookie = r.headers.get('set-cookie').split(';')[0];
r = await worker.fetch(new Request('https://x/api/live', { headers: { Cookie: cookie } }), env); assert.equal(r.status, 200);
const body = await r.json(); assert.ok(body.alerts.length >= 5 && body.live.quotes['ABC.NS']);
r = await worker.fetch(new Request('https://x/__health'), env); const h = await r.json(); console.log(h); assert.equal(h.gate, true);
// fails closed without secrets
r = await worker.fetch(new Request('https://x/__health'), { DB, ASSETS }); assert.equal((await r.json()).gate, false);
console.log('worker tests passed');
