// Node smoke test for web/app.js with a minimal fake DOM and real API fixtures.
//   node tests/web_test.js fixtures.json
'use strict';
const fs = require('fs');
const assert = require('assert');
const fx = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const META = fx._meta;

// ------------------------------------------------------------ fake DOM
class Text { constructor(t) { this.nodeType = 3; this.data = String(t); } get textContent() { return this.data; } }
class El {
  constructor(tag) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {};
    this.listeners = {}; this.className = ''; this.hidden = false; this.value = ''; this.checked = false;
    this.dataset = {}; this.href = '';
    const self = this;
    this.classList = { toggle(c, on) { const s = new Set(self.className.split(' ').filter(Boolean)); on ? s.add(c) : s.delete(c); self.className = [...s].join(' '); } };
  }
  append(...kids) { for (const k of kids) this.children.push(typeof k === 'string' ? new Text(k) : k); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  set textContent(v) { this.children = [new Text(v)]; }
  get textContent() { return this.children.map(c => c.textContent).join(''); }
  walk(fn) { fn(this); for (const c of this.children) if (c.walk) c.walk(fn); }
  querySelector(sel) { let found = null; this.walk(e => { if (!found && e !== this && e.tagName === sel.toUpperCase()) found = e; }); return found; }
  find(pred) { const out = []; this.walk(e => { if (pred(e)) out.push(e); }); return out; }
  async click(ev) { for (const f of this.listeners.click || []) await f(ev || { target: this }); }
}
const body = new El('body');
for (const id of ['status', 'app', 'toast', 'modal', 'modal-title', 'modal-tf', 'modal-tv', 'modal-info', 'chart', 'modal-close']) {
  const e = new El('div'); e.attrs.id = id; body.append(e);
}
const tabs = ['screener', 'scans'].map(v => { const b = new El('button'); b.dataset.view = v; b.className = 'tab'; return b; });
global.document = {
  createElement: t => new El(t), createTextNode: t => new Text(t),
  getElementById: id => { let f = null; body.walk(e => { if (!f && e.attrs && e.attrs.id === id) f = e; }); return f; },
  querySelectorAll: sel => (sel === '.tab' ? tabs : []),
  body: { },
};
global.getComputedStyle = () => ({ color: '#000' });
global.localStorage = { getItem: () => null, setItem() {} };
global.prompt = () => null; global.confirm = () => true;

const calls = [];
global.fetch = async (url, opts) => {
  opts = opts || {}; const key = (opts.method || 'GET') + ' ' + url; calls.push(key);
  if (key in fx) return { ok: true, status: 200, json: async () => fx[key] };
  if (opts.method && opts.method !== 'GET') return { ok: true, status: 200, json: async () => ({ installed: [], channels: {}, id: 1 }) };
  return { ok: false, status: 404, statusText: 'Not Found', json: async () => ({ detail: 'no fixture for ' + key }) };
};

const app = require('../web/app.js');
const text = () => document.getElementById('app').textContent;
const appEl = () => document.getElementById('app');
const buttons = label => appEl().find(e => e.tagName === 'BUTTON' && e.textContent === label);

(async () => {
  // ---------------- pure logic
  const st = app.blankState('daily');
  st.rows = [
    { left: 'close', lag: 0, op: '>', rmode: 'field', rfield: 'sma_50', rmult: 1, rnum: '', rlo: '', rhi: '' },
    { left: 'volume', lag: 0, op: '>', rmode: 'field', rfield: 'vol_avg_20', rmult: 2, rnum: '', rlo: '', rhi: '' },
    { left: 'rsi_14', lag: 1, op: 'between', rmode: 'num', rnum: '', rlo: 40, rhi: 60, rfield: '', rmult: 1 },
    { left: 'adr_pct_20', lag: 0, op: '>=', rmode: 'num', rnum: '4', rfield: '', rmult: 1, rlo: '', rhi: '' },
  ];
  const def = app.buildDefinition(st);
  assert.deepStrictEqual(def.all[0], { left: 'close', op: '>', right: 'sma_50' });
  assert.deepStrictEqual(def.all[1].right, { mul: [2, 'vol_avg_20'] });
  assert.deepStrictEqual(def.all[2], { left: { field: 'rsi_14', lag: 1 }, op: 'between', right: [40, 60] });
  assert.strictEqual(def.all[3].right, 4);
  assert.deepStrictEqual(app.parseDefinition(def).rows.map(r => r.left), ['close', 'volume', 'rsi_14', 'adr_pct_20']);
  assert.throws(() => app.buildDefinition(Object.assign(app.blankState(), { rows: [{ left: 'close', lag: 0, op: '>', rmode: 'num', rnum: '' }] })), /Enter a number/);
  assert.throws(() => app.buildDefinition(app.blankState()), /at least one condition/);
  assert.strictEqual(app.parseDefinition({ all: [{ any: [] }] }), null);                       // nested -> JSON mode
  assert.strictEqual(app.parseDefinition({ all: [{ left: 'a', op: '>', right: { agg: 'max', field: 'h', n: 5 } }] }), null);

  let parsed = 0, json = 0;
  for (const p of fx['GET /api/presets']) {
    const s = app.parseDefinition(p.definition);
    if (!s) { json++; continue; }
    parsed++;
    const back = app.buildDefinition(s);
    const want = Object.assign({ timeframe: 'daily', limit: 500 }, p.definition); delete want.description;
    if (want.sort && !want.sort.dir) want.sort.dir = 'desc';
    assert.deepStrictEqual(back, want, 'round trip failed for ' + p.name);
  }
  assert.ok(parsed >= 8 && json >= 2, `presets parsed=${parsed} json=${json}`);

  // ---------------- views
  await app.init();
  assert.ok(text().includes('Timeframe') && buttons('Run').length === 1, 'screener renders');
  assert.ok(document.getElementById('status').textContent.includes('data:'), 'status shows data date');

  // load a preset through the dropdown path, then run
  const trend = fx['GET /api/presets'].find(p => p.name.includes('Trend Template') && !p.name.includes('VCP'));
  await app.loadDefinition(trend.definition, trend.name, null, false);
  await app.runPreview();
  assert.ok(/\d+ match/.test(document.getElementById('results').textContent), 'results table rendered');
  assert.ok(document.getElementById('results').find(e => e.tagName === 'TR').length > 5, 'rows present');

  // JSON-mode preset (nested)
  const nested = fx['GET /api/presets'].find(p => !app.parseDefinition(p.definition));
  await app.loadDefinition(nested.definition, nested.name, null, false);
  assert.ok(app.S.useJson && text().includes('JSON mode is on'), 'json mode for unsupported preset');

  await app.show('scans');
  assert.ok(text().includes('Saved scans') && appEl().find(e => e.tagName === 'TR').length > 10, 'scans list');

  await app.openHistory(META.scan_id);
  assert.ok(text().includes('By date') && text().includes('stocks on'), 'history by date');
  await buttons('By symbol')[0].click();
  assert.ok(text().includes('days hit'), 'by symbol tab');
  await buttons('Performance')[0].click();
  assert.ok(text().includes('win %') && text().includes('edge'), 'performance tab');

  // chart: library missing, then stubbed
  await app.openChart(META.symbol, 'daily');
  assert.ok(document.getElementById('chart').textContent.includes('not loaded'));
  let series = 0;
  const mk = () => ({ setData() { series++; }, applyOptions() {} });
  global.LightweightCharts = { createChart: () => ({ addCandlestickSeries: mk, addHistogramSeries: mk, addLineSeries: mk,
    priceScale: () => ({ applyOptions() {} }), timeScale: () => ({ fitContent() {} }), remove() {} }) };
  for (const tf of ['daily', 'weekly', 'monthly']) await app.openChart(META.symbol, tf);
  assert.ok(series >= 6, 'chart series populated');
  assert.ok(document.getElementById('modal-tv').href.includes('tradingview.com'));

  console.log('web ok: ' + calls.length + ' api calls, presets parsed=' + parsed + ' json=' + json);
})().catch(e => { console.error('WEB TEST FAILED:', e); process.exit(1); });
