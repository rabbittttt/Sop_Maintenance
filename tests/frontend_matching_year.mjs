import assert from 'node:assert/strict';
import vm from 'node:vm';

const nodes = new Map();
const requests = [];
const element = () => ({
  innerHTML: '',
  textContent: '',
  disabled: false,
  hidden: false,
  onclick: null,
  focus() {},
  querySelector() { return { onclick: null, focus() {}, disabled: false, setAttribute() {} }; },
  querySelectorAll() { return []; },
  setAttribute() {},
});

for (const selector of ['#app', '#page-tools', '#scope-filters', '#primary-actions', '#tools-btn', '#page-title']) {
  nodes.set(selector, element());
}

const document = {
  querySelector: selector => nodes.get(selector) || null,
  querySelectorAll: () => [],
};

const context = vm.createContext({
  document,
  URLSearchParams,
  Date,
  localStorage: { getItem: () => null, setItem() {} },
  request: async path => {
    requests.push(path);
    return {
      year: new URLSearchParams(path.split('?')[1]).get('year'),
      months: [],
      rows: [],
      weeks: [],
      zero_weeks: [],
      model_counts: [],
      decisions: {},
    };
  },
});

import { dashboardSource as source } from './dashboard_source.mjs';
vm.runInContext(source.split("document.addEventListener('click'")[0], context);

const run = code => vm.runInContext(code, context);
run(`
  state = { current_month: '2026-12', plan_end: '2027-12', meta: {}, products: [], plans: [], sales: [], model_sales: [], receipts: [] };
  page = 'matching';
  brand = '';
  model = '';
  api = request;
  syncProductScope = () => {};
  clearPageTools = () => { $('#page-tools').innerHTML = ''; };
  pageHeading = () => '';
  button = () => '';
  planToolIcon = () => '';
`);

// When current_month is in 2026 and matchYear is unset, default to 2027.
assert.equal(run('defaultMatchYear()'), '2027');
assert.equal(run('defaultReceiptMonth()'), '2027-01');
await run('matchingPage()');
assert.equal(new URLSearchParams(requests.at(-1).split('?')[1]).get('year'), '2027');
assert.match(nodes.get('#page-tools').innerHTML, /<strong>2027年<\/strong>/);

// Manual selection keeps the chosen year.
run("matchYear = '2026'");
assert.equal(run('defaultReceiptMonth()'), '2026-11');
await run('matchingPage()');
assert.equal(new URLSearchParams(requests.at(-1).split('?')[1]).get('year'), '2026');
assert.match(nodes.get('#page-tools').innerHTML, /<strong>2026年<\/strong>/);

// In 2027, default year remains 2027 and default receipt month is the previous month.
run("state.current_month = '2027-05'; matchYear = ''");
assert.equal(run('defaultMatchYear()'), '2027');
assert.equal(run('defaultReceiptMonth()'), '2027-04');

// In 2028+, default year follows current_month's year.
run("state.current_month = '2028-01'; matchYear = ''");
assert.equal(run('defaultMatchYear()'), '2028');
assert.equal(run('defaultReceiptMonth()'), '2028-01');

console.log('PASS: matching page defaults to 2027, preserves manual selection, and advances in 2028+.');
