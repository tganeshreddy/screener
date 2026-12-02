'use strict';
/* nse-screener UI - no build step. Pure logic (buildDefinition / parseDefinition)
   is kept separate from DOM code so it can be tested with Node. */

// ====================================================================== pure logic
const OPS = ['>', '>=', '<', '<=', '==', '!=', 'between', 'crosses_above', 'crosses_below'];

function blankRow() {
  return { left: '', lag: 0, op: '>', rmode: 'num', rnum: '', rfield: '', rmult: 1, rlo: '', rhi: '' };
}
function blankState(timeframe) {
  return { timeframe: timeframe || 'daily', match: 'all', rows: [blankRow()], sortBy: 'rs_rating',
           sortDir: 'desc', limit: 500, includeIncomplete: false };
}

function num(v, label) {
  const n = Number(v);
  if (v === '' || v === null || Number.isNaN(n)) throw new Error('Enter a number for ' + label);
  return n;
}

function buildDefinition(state) {
  const conds = state.rows.filter(r => r.left).map(r => {
    const lag = Number(r.lag) || 0;
    const left = lag > 0 ? { field: r.left, lag } : r.left;
    let right;
    if (r.op === 'between') right = [num(r.rlo, r.left + ' (low)'), num(r.rhi, r.left + ' (high)')];
    else if (r.rmode === 'field') {
      if (!r.rfield) throw new Error('Pick a field to compare ' + r.left + ' with');
      const m = Number(r.rmult);
      right = m && m !== 1 ? { mul: [m, r.rfield] } : r.rfield;
    } else right = num(r.rnum, r.left);
    return { left, op: r.op, right };
  });
  if (!conds.length) throw new Error('Add at least one condition');
  const def = { timeframe: state.timeframe };
  def[state.match] = conds;
  if (state.sortBy) def.sort = { by: state.sortBy, dir: state.sortDir || 'desc' };
  if (state.limit) def.limit = Number(state.limit);
  if (state.includeIncomplete) def.include_incomplete = true;
  return def;
}

function parseOperand(o) {
  if (typeof o === 'string') return { kind: 'field', field: o, lag: 0 };
  if (typeof o === 'number') return { kind: 'num', value: o };
  if (o && typeof o === 'object') {
    const keys = Object.keys(o);
    if (typeof o.field === 'string' && keys.every(k => k === 'field' || k === 'lag'))
      return { kind: 'field', field: o.field, lag: o.lag || 0 };
    if (keys.length === 1 && Array.isArray(o.mul) && o.mul.length === 2) {
      const [a, b] = o.mul;
      if (typeof a === 'number' && typeof b === 'string') return { kind: 'mulfield', mult: a, field: b };
      if (typeof b === 'number' && typeof a === 'string') return { kind: 'mulfield', mult: b, field: a };
    }
  }
  return null;
}

/* definition -> builder state, or null when it uses things the builder cannot express
   (nested groups, aggregates, arithmetic...). Callers then fall back to JSON mode. */
function parseDefinition(def) {
  if (!def || typeof def !== 'object') return null;
  const key = def.all ? 'all' : def.any ? 'any' : null;
  if (!key) return null;
  const st = blankState(def.timeframe || 'daily');
  st.match = key;
  st.rows = [];
  st.sortBy = def.sort ? def.sort.by : '';
  st.sortDir = def.sort ? (def.sort.dir || 'desc') : 'desc';
  st.limit = def.limit || 500;
  st.includeIncomplete = !!def.include_incomplete;
  for (const c of def[key]) {
    if (!c || c.all || c.any || c.not) return null;
    const left = parseOperand(c.left);
    if (!left || left.kind !== 'field') return null;
    const row = blankRow();
    row.left = left.field; row.lag = left.lag; row.op = c.op;
    if (c.op === 'between') {
      if (!Array.isArray(c.right) || c.right.length !== 2 || !c.right.every(x => typeof x === 'number')) return null;
      [row.rlo, row.rhi] = c.right;
    } else {
      const r = parseOperand(c.right);
      if (!r) return null;
      if (r.kind === 'num') { row.rmode = 'num'; row.rnum = r.value; }
      else if (r.kind === 'field' && r.lag === 0) { row.rmode = 'field'; row.rfield = r.field; row.rmult = 1; }
      else if (r.kind === 'mulfield') { row.rmode = 'field'; row.rfield = r.field; row.rmult = r.mult; }
      else return null;
    }
    st.rows.push(row);
  }
  return st.rows.length ? st : null;
}

function fmtCell(col, v) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'number') {
    if (Number.isInteger(v) && Math.abs(v) < 1e15) return v.toLocaleString('en-IN');
    return Math.abs(v) >= 1000 ? v.toLocaleString('en-IN', { maximumFractionDigits: 1 }) : v.toFixed(2);
  }
  return String(v);
}
function signClass(col, v) {
  if (typeof v !== 'number') return '';
  if (col.startsWith('chg_') || col.startsWith('ret_') || col.startsWith('gap_') || col.startsWith('pct_from'))
    return v > 0 ? 'pos' : v < 0 ? 'neg' : '';
  return '';
}

// ====================================================================== DOM helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  const props = {};
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value' || k === 'checked' || k === 'selected') props[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(typeof kid === 'object' && kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  for (const [k, v] of Object.entries(props)) el[k] = v;
  return el;
}
const $ = id => document.getElementById(id);

let toastTimer;
function toast(msg, isErr) {
  const t = $('toast');
  t.textContent = msg; t.className = isErr ? 'err' : ''; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, isErr ? 6000 : 2500);
}

async function api(path, opts) {
  opts = opts || {};
  const headers = { 'Content-Type': 'application/json' };
  const tok = localStorage.getItem('token');
  if (tok) headers['X-API-Token'] = tok;
  const res = await fetch('/api' + path, {
    method: opts.method || 'GET', headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (res.status === 401) {
    const t = prompt('API token');
    if (t) { localStorage.setItem('token', t); return api(path, opts); }
    throw new Error('Unauthorized');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

// ====================================================================== app state
const S = {
  view: 'screener', fields: {}, presets: [], state: blankState(), useJson: false, jsonText: '',
  editingId: null, result: null, sortCol: null, sortAsc: false,
  hist: { scan: null, runs: [], date: null, results: null, tab: 'dates', symbols: null, stats: null },
};

async function loadFields(tf) {
  if (!S.fields[tf]) S.fields[tf] = (await api('/fields?timeframe=' + tf)).fields;
  return S.fields[tf];
}

function fieldSelect(tf, value, onchange, withBlank) {
  const groups = {};
  for (const f of S.fields[tf] || []) (groups[f.group] = groups[f.group] || []).push(f.name);
  const sel = h('select', { onchange: e => onchange(e.target.value) },
    withBlank ? h('option', { value: '' }, '— field —') : null,
    Object.keys(groups).sort().map(g =>
      h('optgroup', { label: g }, groups[g].map(n => h('option', { value: n }, n)))));
  sel.value = value || '';
  return sel;
}

// ====================================================================== screener view
function syncJson() {
  if (S.useJson) return;
  try { S.jsonText = JSON.stringify(buildDefinition(S.state), null, 2); } catch (e) { /* incomplete row */ }
}

function currentDefinition() {
  if (S.useJson) {
    try { return JSON.parse(S.jsonText); } catch (e) { throw new Error('Invalid JSON: ' + e.message); }
  }
  return buildDefinition(S.state);
}

function rowEditor(row, idx) {
  const st = S.state, tf = st.timeframe;
  const redraw = () => renderScreener();
  const right = row.op === 'between'
    ? [h('input', { type: 'number', step: 'any', value: row.rlo, placeholder: 'low', oninput: e => { row.rlo = e.target.value; syncJson(); } }),
       h('span', {}, 'and'),
       h('input', { type: 'number', step: 'any', value: row.rhi, placeholder: 'high', oninput: e => { row.rhi = e.target.value; syncJson(); } })]
    : [h('select', { onchange: e => { row.rmode = e.target.value; redraw(); } },
         h('option', { value: 'num', selected: row.rmode === 'num' }, 'number'),
         h('option', { value: 'field', selected: row.rmode === 'field' }, 'field')),
       row.rmode === 'num'
         ? h('input', { type: 'number', step: 'any', value: row.rnum, oninput: e => { row.rnum = e.target.value; syncJson(); } })
         : [h('input', { type: 'number', step: 'any', value: row.rmult, title: 'multiplier', oninput: e => { row.rmult = e.target.value; syncJson(); } }),
            h('span', {}, '×'),
            fieldSelect(tf, row.rfield, v => { row.rfield = v; syncJson(); }, true)]];
  return h('div', { class: 'row' },
    fieldSelect(tf, row.left, v => { row.left = v; syncJson(); }, true),
    h('input', { type: 'number', min: 0, max: 300, value: row.lag, title: 'bars ago (0 = today)', oninput: e => { row.lag = e.target.value; syncJson(); } }),
    h('span', { class: 'muted' }, 'bars ago'),
    h('select', { onchange: e => { row.op = e.target.value; redraw(); } },
      OPS.map(o => h('option', { value: o, selected: o === row.op }, o))),
    right,
    h('button', { class: 'link', title: 'remove', onclick: () => { st.rows.splice(idx, 1); if (!st.rows.length) st.rows.push(blankRow()); syncJson(); redraw(); } }, '✕'));
}

function resultsTable(res) {
  if (!res) return h('div', { class: 'muted' }, 'Run a scan to see matches.');
  let rows = res.rows.slice();
  if (S.sortCol) {
    const c = S.sortCol, dir = S.sortAsc ? 1 : -1;
    rows.sort((a, b) => ((a[c] ?? -Infinity) > (b[c] ?? -Infinity) ? 1 : (a[c] ?? -Infinity) < (b[c] ?? -Infinity) ? -1 : 0) * dir);
  }
  const cols = res.columns.filter(c => c !== 'date');
  const headRow = h('tr', {}, cols.map(c => h('th', {
    onclick: () => { S.sortAsc = S.sortCol === c ? !S.sortAsc : false; S.sortCol = c; renderResults(); } }, c)));
  const cell = (c, r) => c === 'symbol'
    ? h('td', {}, h('button', { class: 'link', onclick: () => openChart(r.symbol, res.timeframe) }, r.symbol))
    : h('td', { class: signClass(c, r[c]) }, fmtCell(c, r[c]));
  const bodyRows = rows.map(r => h('tr', {}, cols.map(c => cell(c, r))));
  const summary = `${res.count} match${res.count === 1 ? '' : 'es'} on ${res.date}` + (res.truncated ? ' (showing first 300)' : '');
  return h('div', {},
    h('div', { class: 'muted' }, summary),
    h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, headRow), h('tbody', {}, bodyRows))));
}

function renderResults() {
  const box = $('results'); if (!box) return;
  box.replaceChildren(resultsTable(S.result));
}

async function runPreview() {
  try {
    const def = currentDefinition();
    S.result = await api('/scan/preview', { method: 'POST', body: { definition: def } });
    S.sortCol = null; renderResults();
  } catch (e) { toast(e.message, true); }
}

async function saveScan() {
  const name = $('scan-name').value.trim();
  if (!name) return toast('Give the scan a name', true);
  try {
    const def = currentDefinition(), alert = $('scan-alert').checked;
    if (S.editingId) {
      const r = await api('/scans/' + S.editingId, { method: 'PUT', body: { name, definition: def, alert_enabled: alert } });
      toast(r.history_reset ? 'Updated - history rebuilt from scratch' : 'Updated');
    } else {
      const r = await api('/scans', { method: 'POST', body: { name, definition: def, alert_enabled: alert } });
      toast(r.run && r.run.error ? 'Saved, but first run failed: ' + r.run.error : 'Saved and history backfilled');
      S.editingId = r.id;
    }
    refreshStatus();
  } catch (e) { toast(e.message, true); }
}

function loadDefinition(def, name, id, alertOn) {
  const parsed = parseDefinition(def);
  S.editingId = id || null;
  S.pendingName = name || ''; S.pendingAlert = !!alertOn;
  if (parsed) { S.state = parsed; S.useJson = false; syncJson(); }
  else { S.useJson = true; S.jsonText = JSON.stringify(def, null, 2); S.state.timeframe = def.timeframe || 'daily'; }
  S.result = null;
  show('screener');
}

async function renderScreener() {
  const app = $('app'); const st = S.state;
  await loadFields(st.timeframe);
  const tfSel = h('select', { onchange: async e => { S.state = blankState(e.target.value); S.useJson = false; syncJson(); S.result = null; await renderScreener(); } },
    ['daily', 'weekly', 'monthly'].map(t => h('option', { value: t, selected: t === st.timeframe }, t)));
  const presetSel = h('select', { id: 'preset' }, h('option', { value: '' }, 'Load a preset…'),
    S.presets.map((p, i) => h('option', { value: i, title: p.description }, p.name + (p.installed ? '' : ''))));
  presetSel.addEventListener('change', e => {
    const p = S.presets[e.target.value]; if (p) loadDefinition(p.definition, p.name, null, false);
  });
  const sortSel = fieldSelect(st.timeframe, st.sortBy, v => { st.sortBy = v; syncJson(); }, true);
  const builder = h('div', {}, st.rows.map(rowEditor),
    h('div', { class: 'row' }, h('button', { onclick: () => { st.rows.push(blankRow()); renderScreener(); } }, '+ condition'),
      h('span', {}, 'Match'),
      h('select', { onchange: e => { st.match = e.target.value; syncJson(); } },
        h('option', { value: 'all', selected: st.match === 'all' }, 'ALL conditions'),
        h('option', { value: 'any', selected: st.match === 'any' }, 'ANY condition')),
      h('span', {}, 'Sort by'), sortSel,
      h('select', { onchange: e => { st.sortDir = e.target.value; syncJson(); } },
        h('option', { value: 'desc', selected: st.sortDir === 'desc' }, 'high → low'),
        h('option', { value: 'asc', selected: st.sortDir === 'asc' }, 'low → high'))));
  const json = h('details', { open: S.useJson },
    h('summary', {}, 'Advanced: JSON definition (aggregates, arithmetic, nested groups)'),
    h('label', { class: 'row' }, h('input', { type: 'checkbox', checked: S.useJson, onchange: e => { S.useJson = e.target.checked; syncJson(); renderScreener(); } }), 'Use this JSON instead of the builder'),
    h('textarea', { id: 'json', oninput: e => { S.jsonText = e.target.value; } }));
  json.querySelector('textarea').value = S.jsonText;

  app.replaceChildren(
    h('div', { class: 'card' },
      h('div', { class: 'row' }, h('span', {}, 'Timeframe'), tfSel, presetSel,
        S.editingId ? h('span', { class: 'badge' }, 'editing saved scan #' + S.editingId) : null),
      S.useJson ? h('div', { class: 'muted' }, 'JSON mode is on - the builder below is ignored.') : builder,
      json,
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: runPreview }, 'Run'),
        h('input', { class: 'name', id: 'scan-name', placeholder: 'Scan name', value: S.pendingName || '' }),
        h('label', {}, h('input', { type: 'checkbox', id: 'scan-alert', checked: S.pendingAlert }), ' alert me'),
        h('button', { onclick: saveScan }, S.editingId ? 'Update scan' : 'Save scan'),
        S.editingId ? h('button', { onclick: () => { S.editingId = null; S.pendingName = ''; renderScreener(); } }, 'New') : null)),
    h('div', { class: 'card', id: 'results' }));
  renderResults();
}

// ====================================================================== saved scans view
async function renderScans() {
  const app = $('app');
  const scans = await api('/scans');
  const btn = (label, fn, cls) => h('button', { class: cls || '', onclick: fn }, label);

  const rowActions = s => h('td', {},
    btn('History', () => openHistory(s.id), 'primary'), ' ',
    btn('Edit', () => loadDefinition(s.definition, s.name, s.id, s.alert_enabled)), ' ',
    btn('Rebuild', async () => {
      try { await api('/scans/' + s.id + '/run?mode=backfill', { method: 'POST' }); toast('History rebuilt'); renderScans(); }
      catch (e) { toast(e.message, true); }
    }), ' ',
    btn('Delete', async () => {
      if (!confirm('Delete "' + s.name + '" and its history?')) return;
      await api('/scans/' + s.id, { method: 'DELETE' }); renderScans();
    }, 'danger'));

  const alertToggle = s => h('td', {}, h('input', {
    type: 'checkbox', checked: !!s.alert_enabled,
    onchange: async e => {
      await api('/scans/' + s.id, { method: 'PUT', body: { alert_enabled: e.target.checked } });
      toast('Alert ' + (e.target.checked ? 'on' : 'off'));
    } }));

  const scanRow = s => h('tr', {},
    h('td', { class: 'left' }, s.name, s.last_error ? h('div', { class: 'err' }, s.last_error) : null),
    h('td', {}, s.timeframe), h('td', {}, s.last_run_date || '—'), h('td', {}, s.last_hit_count ?? '—'),
    alertToggle(s), rowActions(s));

  const heads = ['Name', 'Timeframe', 'Last bar', 'Hits', 'Alert', ''];
  const table = h('div', { class: 'scroll' }, h('table', {},
    h('thead', {}, h('tr', {}, heads.map((c, i) => h('th', { class: i === 0 ? 'left' : '' }, c)))),
    h('tbody', {}, scans.map(scanRow))));

  const installPresets = async () => {
    const r = await api('/presets/install', { method: 'POST', body: {} });
    toast('Installed ' + r.installed.length + ' presets');
    S.presets = await api('/presets'); renderScans();
  };
  const testAlert = async () => {
    try { const r = await api('/alerts/test', { method: 'POST' }); toast('Test sent: ' + JSON.stringify(r.channels)); }
    catch (e) { toast(e.message, true); }
  };
  app.replaceChildren(h('div', { class: 'card' },
    h('div', { class: 'row' }, h('strong', {}, 'Saved scans'),
      btn('Install starter presets', installPresets), btn('Send test alert', testAlert)),
    scans.length ? table : h('p', { class: 'muted' }, 'No saved scans yet. Install the starter presets or save one from the Screener.')));
}

// ====================================================================== history view
async function openHistory(id) {
  const r = await api('/scans/' + id + '/runs');
  Object.assign(S.hist, { scan: r.scan, runs: r.runs, date: r.runs.length ? r.runs[0].run_date : null, tab: 'dates', symbols: null, stats: null, results: null });
  if (S.hist.date) S.hist.results = await api('/scans/' + id + '/results/' + S.hist.date);
  show('history');
}

function renderHistory() {
  const H = S.hist, app = $('app');
  const tab = (key, label) => h('button', { class: H.tab === key ? 'primary' : '', onclick: async () => {
    H.tab = key;
    if (key === 'symbols' && !H.symbols) H.symbols = (await api('/scans/' + H.scan.id + '/symbols')).symbols;
    if (key === 'stats' && !H.stats) H.stats = await api('/scans/' + H.scan.id + '/stats');
    renderHistory(); } }, label);
  let body;
  if (H.tab === 'dates') {
    const res = H.results;
    body = h('div', { class: 'grid2' },
      h('div', { class: 'runlist scroll' }, H.runs.map(r => h('button', { class: r.run_date === H.date ? 'active' : '', onclick: async () => {
        H.date = r.run_date; H.results = await api('/scans/' + H.scan.id + '/results/' + r.run_date); renderHistory(); } },
        r.run_date, h('span', { class: 'muted' }, ` · ${r.hit_count} hits`), r.new_count ? h('span', { class: 'badge' }, '+' + r.new_count) : null))),
      h('div', {}, res ? [
        h('div', { class: 'muted' }, `${res.rows.length} stocks on ${res.run_date}` + (res.previous_date ? ` (vs ${res.previous_date})` : '')),
        res.dropped.length ? h('div', { class: 'muted' }, 'Dropped out: ' + res.dropped.join(', ')) : null,
        h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, h('tr', {}, ['symbol', 'close', ...Object.keys((res.rows[0] || {}).snapshot || {})].map(c => h('th', {}, c)))),
          h('tbody', {}, res.rows.map(r => h('tr', {},
            h('td', {}, h('button', { class: 'link', onclick: () => openChart(r.symbol, H.scan.timeframe) }, r.symbol), r.is_new ? h('span', { class: 'badge' }, 'new') : null),
            h('td', {}, fmtCell('close', r.close)),
            Object.entries(r.snapshot).map(([k, v]) => h('td', { class: signClass(k, v) }, fmtCell(k, v))))))))] : h('div', { class: 'muted' }, 'No runs yet.')));
  } else if (H.tab === 'symbols') {
    body = h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, h('tr', {}, ['symbol', 'days hit', 'first', 'last'].map(c => h('th', {}, c)))),
      h('tbody', {}, (H.symbols || []).map(r => h('tr', {},
        h('td', {}, h('button', { class: 'link', onclick: () => openChart(r.symbol, H.scan.timeframe) }, r.symbol)),
        h('td', {}, r.days_hit), h('td', {}, r.first_hit), h('td', {}, r.last_hit))))));
  } else {
    const st = H.stats;
    body = !st || !st.hits ? h('div', { class: 'muted' }, 'No hits to measure yet.') : h('div', {},
      h('div', { class: 'muted' }, `${st.hits} hits over ${st.dates} days. Forward return = close N trading days after the hit; "edge" = average minus the whole universe on the same days.`),
      h('table', {}, h('thead', {}, h('tr', {}, ['After', 'n', 'win %', 'avg %', 'median %', 'best %', 'worst %', 'universe %', 'edge %'].map(c => h('th', {}, c)))),
        h('tbody', {}, Object.entries(st.horizons).map(([n, v]) => h('tr', {}, h('td', {}, n + ' d'),
          ['n', 'win_rate', 'avg', 'median', 'best', 'worst', 'universe_avg', 'edge'].map(k => h('td', { class: (k === 'edge' || k === 'avg') && v[k] != null ? (v[k] > 0 ? 'pos' : 'neg') : '' }, v[k] ?? '—')))))));
  }
  app.replaceChildren(h('div', { class: 'card' },
    h('div', { class: 'row' }, h('button', { onclick: () => show('scans') }, '← Saved scans'), h('strong', {}, H.scan.name),
      h('span', { class: 'muted' }, H.scan.timeframe), tab('dates', 'By date'), tab('symbols', 'By symbol'), tab('stats', 'Performance')), body));
}

// ====================================================================== chart modal
let chartObj = null;
async function openChart(symbol, tf) {
  tf = tf || 'daily';
  $('modal').hidden = false;
  $('modal-title').textContent = symbol;
  $('modal-tv').href = 'https://www.tradingview.com/chart/?symbol=' + encodeURIComponent('NSE:' + symbol.replace(/[&-]/g, '_'));
  const tfBox = $('modal-tf');
  tfBox.replaceChildren(...['daily', 'weekly', 'monthly'].map(t => h('button', { class: t === tf ? 'primary' : '', onclick: () => openChart(symbol, t) }, t[0].toUpperCase())));
  const box = $('chart'); box.replaceChildren();
  try {
    const d = await api('/symbols/' + encodeURIComponent(symbol) + '/ohlc?timeframe=' + tf);
    const L = d.latest, bits = ['close', 'rs_rating', 'adr_pct_20', 'pct_from_high_52w', 'vcp_flag'].filter(k => L[k] != null).map(k => k + ' ' + fmtCell(k, L[k]));
    $('modal-info').textContent = L.date + '  ·  ' + bits.join('  ·  ');
    if (typeof LightweightCharts === 'undefined') { box.textContent = 'Chart library not loaded (needs internet access to unpkg.com).'; return; }
    chartObj = LightweightCharts.createChart(box, { autoSize: true, layout: { background: { color: 'transparent' }, textColor: getComputedStyle(document.body).color }, grid: { vertLines: { color: 'rgba(128,128,128,.15)' }, horzLines: { color: 'rgba(128,128,128,.15)' } } });
    const candles = chartObj.addCandlestickSeries({ upColor: '#26a641', downColor: '#f85149', borderVisible: false, wickUpColor: '#26a641', wickDownColor: '#f85149' });
    candles.setData(d.candles);
    const vol = chartObj.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol' });
    chartObj.priceScale('vol').applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    vol.setData(d.volume.map(v => ({ time: v.time, value: v.value, color: v.up ? 'rgba(38,166,65,.45)' : 'rgba(248,81,73,.45)' })));
    const colors = ['#f0883e', '#a371f7', '#58a6ff', '#d29922', '#8b949e'];
    Object.entries(d.overlays).forEach(([name, data], i) => chartObj.addLineSeries({ color: colors[i % colors.length], lineWidth: 1, title: name, priceLineVisible: false, lastValueVisible: false }).setData(data));
    chartObj.timeScale().fitContent();
  } catch (e) { box.textContent = e.message; }
}
function closeChart() { $('modal').hidden = true; if (chartObj) { chartObj.remove(); chartObj = null; } }

// ====================================================================== shell
async function refreshStatus() {
  try {
    const hl = await api('/health');
    $('status').textContent = hl.last_date ? `data: ${hl.last_date} · ${hl.eligible_count ?? '?'} stocks` + (hl.signals_errors ? ' · detector errors!' : '') : 'no data yet - run the worker';
  } catch (e) { $('status').textContent = e.message; }
}

async function show(view) {
  S.view = view;
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  try {
    if (view === 'screener') await renderScreener();
    else if (view === 'scans') await renderScans();
    else if (view === 'history') renderHistory();
  } catch (e) { $('app').replaceChildren(h('div', { class: 'card err' }, e.message)); }
}

async function init() {
  document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => show(b.dataset.view)));
  $('modal-close').addEventListener('click', closeChart);
  $('modal').addEventListener('click', e => { if (e.target.id === 'modal') closeChart(); });
  await refreshStatus();
  try { S.presets = await api('/presets'); } catch (e) { /* shown by status */ }
  syncJson();
  await show('screener');
}

if (typeof window !== 'undefined' && typeof module === 'undefined') window.addEventListener('DOMContentLoaded', init);
if (typeof module !== 'undefined') module.exports = { buildDefinition, parseDefinition, blankState, fmtCell, signClass, S, init, show, openHistory, openChart, renderScreener, renderScans, renderHistory, loadDefinition, runPreview };
