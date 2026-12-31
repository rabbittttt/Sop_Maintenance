import assert from 'node:assert/strict';
import vm from 'node:vm';
import {dashboardSource as source} from './dashboard_source.mjs';

const appEl = {
  innerHTML: '',
  appended: '',
  insertAdjacentHTML(_pos, html) { this.appended += html; },
  querySelector() { return null; },
};
const toolsEl = { innerHTML: '' };
const periodEl = { innerHTML: '' };
const primaryEl = { innerHTML: '' };
const optionsEl = { innerHTML: '' };
const storage = new Map();

function makeEl(tag, initial = {}) {
  const listeners = {};
  const attrs = new Map();
  return {
    tagName: tag.toUpperCase(),
    innerHTML: initial.innerHTML || '',
    textContent: '',
    value: initial.value || '',
    disabled: false,
    hidden: false,
    scrollLeft: 0,
    scrollWidth: 0,
    clientWidth: 0,
    isConnected: true,
    dataset: initial.dataset || {},
    style: {},
    classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.get(k) ?? null; },
    addEventListener(k, fn) { listeners[k] = fn; },
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
  };
}

const context = vm.createContext({
  localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)) },
  document: {
    baseURI: 'http://127.0.0.1:8876/',
    body: { append() {} },
    createElement: tag => makeEl(tag),
    querySelectorAll: () => [],
    querySelector: s => ({
      '#app': appEl,
      '#page-tools': toolsEl,
      '#plan-period': periodEl,
      '#primary-actions': primaryEl,
      '#plan-options': optionsEl,
    })[s] || null,
  },
  AbortSignal,
  URL,
  URLSearchParams,
  innerWidth: 1440,
  innerHeight: 900,
});
vm.runInContext(source.split("document.addEventListener('click'")[0], context);
const run = code => vm.runInContext(code, context);

run(`
  state = {
    current_month: '2026-10', plan_end: '2027-06', history_months: ['2026-09'],
    meta: { quality: [] },
    products: [
      { id: 'a', brand: '智界', model: 'R7 2027款', version: 'Pro', generation: '智界 R7 2027款', active: true },
      { id: 'b', brand: '智界', model: 'R7 2027款', version: 'Max', generation: '智界 R7 2027款', active: true },
      { id: 'c', brand: '智界', model: 'S7 2026款', version: 'Ultra', generation: '智界 S7 2026款', active: true },
    ],
    plans: [
      { product_id: 'a', month: '2026-10', sop: 100 },
      { product_id: 'b', month: '2026-10', sop: 200 },
    ],
    sales: [],
    model_sales: [],
    plan_metrics: [
      { brand: '智界', model: 'R7 2027款', month: '2026-09', metric: 'monthly_stock', quantity: 320, versions: { a: 120, b: 200 } },
      { brand: '智界', model: 'R7 2027款', month: '2026-10', metric: 'monthly_stock', quantity: 280, versions: { a: 100, b: 180 } },
    ],
  };
  page = 'planning'; range = 'rolling'; brand = ''; model = ''; query = ''; gridDraft = null;
  indexData();
`);

// 1. Model dropdown choices exclude version rows.
const allChoices = JSON.parse(run("JSON.stringify(scopeChoices(products({applyFilters:false}), ''))"));
assert.deepEqual(allChoices.map(c => c.model), ['', 'R7 2027款', 'S7 2026款']);
assert.ok(allChoices.every(c => !c.version && !c.id));
assert.equal(run("scopeChoices(products({applyFilters:false}), 'Pro').length"), 0);

// 2. Normal planning table renders clickable model name link alongside caret expand button.
run('planning()');
assert.match(appEl.innerHTML, /class="row-caret" data-expand="智界\|R7 2027款"/);
assert.match(appEl.innerHTML, /class="model-name-link" data-select-brand="智界" data-select-model="R7 2027款"/);

// 3. Edit mode keeps the single row-toggle button on model names.
run(`gridDraft={rows:new Map(),modelRows:new Map(),owner:'t',reason:'r',mode:'detail',signature:'',saving:false,uncertain:false,request:null,error:'',historicalReceiptCorrection:false,committee:null};planning();`);
assert.match(appEl.innerHTML, /class="model-name row-toggle" data-expand="智界\|R7 2027款"/);
assert.doesNotMatch(appEl.innerHTML, /class="model-name-link"/);
run('gridDraft=null;');

// 4. Dual trend charts + dimension selector + stock panel render with 订单总览 exact styling.
const cards = new Map();
const makeCard = kind => {
  const heading = makeEl('h2');
  const body = makeEl('div');
  const nav = makeEl('div');
  const card = makeEl('section', { dataset: { trendKind: kind } });
  card.querySelector = s => s === 'h2' ? heading : s === '.trend-body' ? body : s === '.trend-nav' ? nav : null;
  card.querySelectorAll = () => [];
  card._heading = heading;
  card._body = body;
  return card;
};
const orderDimSelect = makeEl('select');
const lockDimSelect = makeEl('select');
const modelSelect = makeEl('select');
const annBtn = makeEl('button', { dataset: { trendAnnotations: '' } });
const grainBtns = ['day', 'week', 'month'].map(g => makeEl('button', { dataset: { grain: g } }));
const wrap = makeEl('div');
wrap.querySelector = s => {
  if (s === '[data-trend-dim="orders"]') return orderDimSelect;
  if (s === '[data-trend-dim="locks"]') return lockDimSelect;
  if (s === '[data-trend-model]') return modelSelect;
  if (s === '[data-trend-annotations]') return annBtn;
  if (s === '[data-trend-kind="orders"]') return cards.get('orders');
  if (s === '[data-trend-kind="locks"]') return cards.get('locks');
  return null;
};
wrap.querySelectorAll = s => s === '[data-grain]' ? grainBtns : [];
cards.set('orders', makeCard('orders'));
cards.set('locks', makeCard('locks'));

appEl.appended = '';
appEl.querySelector = s => s === '.model-reports' ? wrap : null;

appEl.appended = '';
run(`
  state.products.push(
    { id: 'x1', brand: '享界', model: 'S9&S9T 2026款', version: '汇总', generation: '享界 S9&S9T 2026款', summary_generation: '享界 S9&S9T 2026款', active: true }
  );
  indexData();
  api = async path => {
    if (path.startsWith('/api/order-trend')) {
      return {
        subject: '智界 R7 2027款',
        is_combined: false,
        dimensions: ['版本', '动力'],
        default_dimension: '版本',
        orders_dimensions: ['版本', '动力'],
        orders_default_dimension: '版本',
        locks_dimensions: ['版本', '动力'],
        locks_default_dimension: '动力',
        stage_annotations: [
          { date: '2026-10-01', text: '智界 R7 2027款 大定开始', source: 'stage' },
        ],
        annotations: [
          { date: '2026-10-06', text: '政策加码', source: 'user' },
          { date: '2026-10-08', text: '门店试驾开启', source: 'user' },
        ],
        orders: {
          week: {
            periods: ['2026-W39', '2026-W40', '2026-W41'],
            totals: [0, 120, 180],
            by_dimension: {
              '版本': [
                { name: 'Pro', values: [0, 0.4, 0.5] },
                { name: 'Max', values: [0, 0.6, 0.5] },
              ],
              '动力': [
                { name: '增程', values: [0, 0.7, 0.8] },
                { name: '纯电', values: [0, 0.3, 0.2] },
              ],
            },
          },
        },
        locks: {
          week: {
            periods: ['2026-W39', '26-WK40', '2026-W41'],
            totals: [10, 90, 140],
            by_dimension: {
              '版本': [
                { name: 'Pro', values: [0.5, 0.5, 0.4] },
                { name: 'Max', values: [0.5, 0.5, 0.6] },
              ],
              '动力': [
                { name: '增程', values: [0.6, 0.6, 0.7] },
                { name: '纯电', values: [0.4, 0.4, 0.3] },
              ],
            },
          },
        },
      };
    }
    return {};
  };
  brand = '智界'; model = 'R7 2027款';
  planning();
`);

await new Promise(r => setTimeout(r, 20));

// Initial markup includes left orders card, right locks card, cross-brand model picker, prominent reset button, separate dimension selectors, annotation toggle, and stock panel.
assert.match(appEl.appended, /data-trend-kind="orders"[^]*?留存大定趋势[^]*?data-trend-dim="orders"[^]*?data-trend-kind="locks"[^]*?交车锁单趋势[^]*?data-trend-dim="locks"/);
assert.match(appEl.appended, /<optgroup label="智界">[^]*?value="智界&#9;R7 2027款"|value="智界\tR7 2027款"/);
assert.match(appEl.appended, /<optgroup label="享界">[^]*?S9&amp;S9T 2026款/);
assert.match(appEl.appended, /class="button small trend-reset-btn" data-trend-reset>← 返回全部车型<\/button>/);
assert.match(appEl.appended, /data-trend-annotations/);
assert.match(appEl.appended, /隐藏批注/);
assert.match(appEl.appended, /库存情况/);
assert.match(appEl.appended, /较2026\.09 -40/);
assert.match(appEl.appended, /280/);
assert.match(appEl.appended, /Pro/);

// Rendered SVG uses exact pastel palette + red total labels + trims leading zero from orders chart.
const orderSvg = cards.get('orders')._body.innerHTML;
const lockSvg = cards.get('locks')._body.innerHTML;
assert.match(orderSvg, /class="stacked-chart"/);
assert.match(orderSvg, /fill="#FFF2CC"/);
assert.match(orderSvg, /fill="#E2F0D9"/);
assert.match(orderSvg, /class="chart-data-label total-label"/);
assert.doesNotMatch(orderSvg, /2026-W39/, 'Leading zero order week must be trimmed like 订单总览.');
assert.match(orderSvg, /2026-W40/);
assert.match(lockSvg, /2026-W39/);

// Default independent dimensions: orders -> 版本 (Pro/Max), locks -> 动力 (增程/纯电).
assert.match(orderDimSelect.innerHTML, /value="版本" selected/);
assert.match(orderDimSelect.innerHTML, /value="动力"/);
assert.match(lockDimSelect.innerHTML, /value="动力" selected/);
assert.match(orderSvg, /Pro/);
assert.match(lockSvg, /增程/);

// Both charts render stage annotations (matching both YYYY-WNN and YY-WKNN) and multi-note count pills ("2条").
assert.match(orderSvg, /class="trend-annotation" data-annotation-period="2026-W40"/);
assert.match(orderSvg, /class="trend-annotation-box"/);
assert.match(orderSvg, /class="trend-annotation-stem"/);
assert.match(orderSvg, /class="trend-annotation-tip"/);
assert.match(orderSvg, /大定开始/);
assert.match(orderSvg, /2条/);
assert.match(orderSvg, /政策加码/);
assert.match(lockSvg, /class="trend-annotation" data-annotation-period="2026-W40"/);
assert.match(lockSvg, /2条/);

// Toggle annotations off and back on.
wrap.onclick({ target: { closest: () => annBtn }, stopPropagation() {} });
assert.equal(annBtn.textContent, '显示批注');
assert.equal(annBtn.getAttribute('aria-pressed'), 'false');
assert.doesNotMatch(cards.get('orders')._body.innerHTML, /class="trend-annotation"/);
assert.doesNotMatch(cards.get('locks')._body.innerHTML, /class="trend-annotation"/);

wrap.onclick({ target: { closest: () => annBtn }, stopPropagation() {} });
assert.equal(annBtn.textContent, '隐藏批注');
assert.equal(annBtn.getAttribute('aria-pressed'), 'true');
assert.match(cards.get('orders')._body.innerHTML, /class="trend-annotation"/);
assert.match(cards.get('locks')._body.innerHTML, /class="trend-annotation"/);

// Switch orders dimension to 动力; locks remains independently controlled.
orderDimSelect.value = '动力';
orderDimSelect.onchange();
assert.match(cards.get('orders')._body.innerHTML, /增程/);
assert.match(lockDimSelect.innerHTML, /value="动力" selected/);

// Switch locks dimension to 版本; orders stays on 动力.
lockDimSelect.value = '版本';
lockDimSelect.onchange();
assert.match(cards.get('locks')._body.innerHTML, /Pro/);
assert.match(cards.get('orders')._body.innerHTML, /增程/);

// Cross-brand switcher calls applyScopeChoice with the selected brand and model.
let switched = null;
context.applyScopeChoice = choice => { switched = choice; };
modelSelect.value = '享界\tS9&S9T 2026款';
modelSelect.onchange();
assert.deepEqual(JSON.parse(JSON.stringify(switched)), { brand: '享界', model: 'S9&S9T 2026款' });

// Combined/summary generation: orders MUST default to 代际 even though single-generation orders pref was 动力.
run(`
  api = async path => {
    if (path.startsWith('/api/order-trend')) {
      return {
        subject: '享界 S9&S9T 2026款',
        is_combined: true,
        dimensions: ['代际', '版本', '动力'],
        default_dimension: '代际',
        orders_dimensions: ['代际', '版本', '动力'],
        orders_default_dimension: '代际',
        locks_dimensions: ['代际', '版本', '动力'],
        locks_default_dimension: '动力',
        orders: {
          month: {
            periods: ['2026-09', '2026-10'],
            totals: [300, 600],
            by_dimension: {
              '代际': [
                { name: '享界 S9 2026款', values: [0.33, 0.4] },
                { name: '享界 S9T 2026款', values: [0.67, 0.6] },
              ],
              '版本': [{ name: 'Max', values: [1, 1] }],
              '动力': [{ name: '增程', values: [0.7, 0.7] }, { name: '纯电', values: [0.3, 0.3] }],
            },
          },
        },
        locks: {
          month: {
            periods: ['2026-09', '2026-10'],
            totals: [200, 400],
            by_dimension: {
              '代际': [
                { name: '享界 S9 2026款', values: [0.5, 0.5] },
                { name: '享界 S9T 2026款', values: [0.5, 0.5] },
              ],
              '版本': [{ name: 'Max', values: [1, 1] }],
              '动力': [{ name: '增程', values: [0.6, 0.6] }, { name: '纯电', values: [0.4, 0.4] }],
            },
          },
        },
      };
    }
    return {};
  };
  brand = '享界'; model = 'S9&S9T 2026款';
  planning();
`);
await new Promise(r => setTimeout(r, 20));
assert.match(orderDimSelect.innerHTML, /value="代际" selected/);
assert.match(cards.get('orders')._body.innerHTML, /享界 S9 2026款/);
assert.match(cards.get('orders')._body.innerHTML, /享界 S9T 2026款/);
// Locks preserved its own preference ('版本' chosen earlier) independently of orders.
assert.match(lockDimSelect.innerHTML, /value="版本" selected/);
assert.match(cards.get('locks')._body.innerHTML, /Max/);

console.log('PASS: model-only filter, clickable model rows, dual overview-style trend charts, independent orders/locks dimensions, combined-generation 代际 default, trend annotations (W/WK + toggle), leading-zero trim, and stock panel.');
