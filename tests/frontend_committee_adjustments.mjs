import assert from 'node:assert/strict';
import vm from 'node:vm';

import {dashboardSource as source} from './dashboard_source.mjs';

const nodes = new Map();
const dialogs = [];
const makeElement = (id = '') => {
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    value: '',
    disabled: false,
    onclick: null,
    onchange: null,
    querySelector: sel => nodes.get(sel) || null,
    querySelectorAll: () => [],
  };
  return el;
};

const selectors = [
  '#app',
  '#page-tools',
  '#adjustment-series',
  '#adjustment-month',
  '#adjustment-brand',
  '#adjustment-model',
  '#adjustment-summary',
];
for (const sel of selectors) nodes.set(sel, makeElement(sel.slice(1)));
nodes.get('#adjustment-month').value = '2026-11';

const context = vm.createContext({
  document: {
    querySelector: sel => nodes.get(sel) || null,
    querySelectorAll: () => [],
  },
  localStorage: {getItem: () => null, setItem() {}},
  openDialog: html => dialogs.push(html),
  pageHeading: () => '<h1>计委调整复盘</h1>',
});

vm.runInContext(source.split("document.addEventListener('click'")[0], context);
const run = code => vm.runInContext(code, context);

run("openDialog = html => { globalThis.__lastDialog = html; }; state = {current_month: '2026-12', products: []};");

const step = (day, period, level, meeting_no, brand, plan, delta = null, gain = null) => ({
  label: `${period} · ${brand ? `${brand}三级计委` : `${'一二三'[level - 1]}级计委`} · 第 ${meeting_no} 次`,
  day,
  period,
  level,
  meeting_no,
  brand,
  plan,
  delta,
  gain,
  lead_days: 10,
  issue: '',
  flags: [],
  records: [{id: 1, plan, day, recorded_at: `${day}T10:00:00+08:00`, dated_at: null}],
});

const report = {
  series: [
    {
      model_key: '享界|S9 2026款',
      month: '2026-11',
      scope: 'model',
      status: '已结算',
      receipt: 12000,
      net: 1000,
      counts: {up: 1, down: 0, unchanged: 0, reversal: 0, returned: 0},
      issues: [],
      steps: [
        step('2026-10-06', '2026-10', 3, 1, '享界', 10000),
        step('2026-10-14', '2026-10', 2, 2, '', 11000, 1000, 1000),
        step('2026-10-20', '2026-10', 1, 1, '', 11500, 500, 500),
      ],
    },
    {
      model_key: '智界|R7 2026款',
      month: '2026-11',
      scope: 'model',
      status: '已结算',
      receipt: 9000,
      net: 500,
      counts: {up: 1, down: 0, unchanged: 0, reversal: 0, returned: 0},
      issues: [],
      steps: [
        step('2026-10-05', '2026-10', 3, 1, '智界', 8000),
        step('2026-10-12', '2026-10', 2, 1, '', 8500, 500, 500),
        step('2026-10-20', '2026-10', 1, 1, '', 8800, 300, 300),
      ],
    },
  ],
  summary: [],
};

context.__report = report;
run("renderAdjustments(document.querySelector('#app'), __report, {model:'', brand:'', month:'2026-11'});");

const results = nodes.get('#adjustment-series');
const allHtml = results.innerHTML;
for (const id of ['adjustment-month','adjustment-brand','adjustment-model','adjustment-summary']) {
  assert.ok(nodes.get('#page-tools').innerHTML.includes(`id="${id}"`));
  assert.ok(!nodes.get('#app').innerHTML.includes(`id="${id}"`));
}
const sectionMatches = [...allHtml.matchAll(/<section class="adjustment-brand-group" data-adjustment-brand="([^"]+)">([\s\S]*?)<\/section>/g)];
assert.equal(sectionMatches.length, 2, 'Expected two brand sections under 全部品牌.');

const sections = Object.fromEntries(sectionMatches.map(([, brand, body]) => [brand, body]));
assert.deepEqual(Object.keys(sections), ['智界', '享界']);

const zhijieHead = sections['智界'].match(/<thead>([\s\S]*?)<\/thead>/)?.[1] || '';
assert.match(zhijieHead, /智界三级计委/);
assert.match(zhijieHead, /二级计委/);
assert.match(zhijieHead, /一级计委/);
assert.doesNotMatch(zhijieHead, /享界三级计委/);
assert.doesNotMatch(zhijieHead, /10\/14/);

const xiangjieHead = sections['享界'].match(/<thead>([\s\S]*?)<\/thead>/)?.[1] || '';
assert.match(xiangjieHead, /享界三级计委/);
assert.match(xiangjieHead, /二级计委 · 2/);
assert.match(xiangjieHead, /一级计委/);
assert.doesNotMatch(xiangjieHead, /智界三级计委/);
assert.doesNotMatch(xiangjieHead, /10\/12/);

const rowIndices = [...allHtml.matchAll(/data-adjustment-row="(\d+)"/g)].map(m => Number(m[1]));
assert.deepEqual(rowIndices, [0, 1], 'Row indices must stay aligned with the full filtered array.');

// Clicking the second brand's model row opens 享界 · S9 2026款 detail dialog.
const targetBtn = {dataset: {adjustmentRow: '1'}};
results.onclick({target: {closest: sel => sel === '[data-adjustment-row]' ? targetBtn : null}});
assert.match(run('globalThis.__lastDialog'), /享界 · S9 2026款/);
assert.doesNotMatch(run('globalThis.__lastDialog'), /智界 · R7 2026款/);

// Single-brand filter renders a single .adjustment-grid without .adjustment-brand-group wrapper.
run("renderAdjustments(document.querySelector('#app'), __report, {model:'', brand:'享界', month:'2026-11'});");
const singleHtml = nodes.get('#adjustment-series').innerHTML;
assert.doesNotMatch(singleHtml, /adjustment-brand-group/);
assert.match(singleHtml, /class="table-scroll adjustment-grid"/);
const singleHead = singleHtml.match(/<thead>([\s\S]*?)<\/thead>/)?.[1] || '';
assert.match(singleHead, /享界三级计委/);
assert.match(singleHead, /二级计委 · 2/);
assert.match(singleHead, /一级计委/);
assert.doesNotMatch(singleHead, /智界三级计委/);
assert.doesNotMatch(singleHead, /10\/12/);

// Defensive check: adjustmentMeetings filters out steps explicitly tagged with another brand.
context.__mixedRows = [
  {
    model_key: '智界|R7 2026款',
    month: '2026-11',
    scope: 'model',
    status: '已结算',
    receipt: 9000,
    steps: [
      step('2026-10-05', '2026-10', 3, 1, '智界', 8000),
      step('2026-10-06', '2026-10', 3, 1, '享界', 8100),
      step('2026-10-12', '2026-10', 2, 1, '', 8500),
    ],
    issues: [],
  },
];
const filteredBrands = [...run("adjustmentMeetings(__mixedRows, '智界').ordered.map(([, s]) => s.brand)")];
assert.deepEqual(filteredBrands, ['智界', '']);

// Issues-only brand renders cleanly with 暂无可排序计委 without crashing.
context.__issueReport = {
  series: [
    ...report.series,
    {
      model_key: '问界|M9 2026款',
      month: '2026-11',
      scope: 'model',
      status: '缺少实际入库量',
      receipt: null,
      net: null,
      counts: {up: 0, down: 0, unchanged: 0, reversal: 0, returned: 0},
      issues: [{issue: '缺少实际决议日期', day: null, period: '2026-10', level: 3, meeting_no: 1, brand: '问界', plan: 5000, flags: [], records: []}],
      steps: [],
    },
  ],
  summary: [],
};
run("renderAdjustments(document.querySelector('#app'), __issueReport, {model:'', brand:'', month:'2026-11'});");
const issueHtml = nodes.get('#adjustment-series').innerHTML;
assert.match(issueHtml, /data-adjustment-brand="问界"[\s\S]*暂无可排序计委/);

console.log('frontend_committee_adjustments: OK');
