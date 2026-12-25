import assert from 'node:assert/strict';
import vm from 'node:vm';
import { dashboardSource as source } from './dashboard_source.mjs';

const exported = [];
const context = vm.createContext({
  document: { querySelector: () => null, querySelectorAll: () => [] },
  Date,
  localStorage: { getItem: () => null, setItem() {} },
});
vm.runInContext(source.split("document.addEventListener('click'")[0], context);

const run = code => vm.runInContext(code, context);
context.captureExport = (name, header, rows) => exported.push({ name, header, rows });
run(`
  state = { current_month: '2026-12', plan_end: '2027-12', meta: {}, products: [], plans: [], sales: [], model_sales: [], receipts: [] };
  matchYear = '2026';
  brand = '智界';
  model = '';
  exportCSV = captureExport;
`);

const decisions = {
  1:  { level: 'L2', period: '2026-10', meeting_no: 1, meeting_date: '2026-10-26', recorded_at: '2026-10-26T10:00:00+08:00', brand: '' },
  24: { level: 'L3', period: '2026-10', meeting_no: 2, meeting_date: '2026-10-29', recorded_at: '2026-10-29T10:00:00+08:00', brand: '智界' },
  25: { level: 'L3', period: '2026-11', meeting_no: 1, meeting_date: '2026-11-17', recorded_at: '2026-11-17T10:00:00+08:00', brand: '智界' },
  26: { level: 'L3', period: '2026-11', meeting_no: 2, meeting_date: '2026-11-20', recorded_at: '2026-11-20T10:00:00+08:00', brand: '智界' },
  30: { level: 'L3', period: '2026-11', meeting_no: 3, meeting_date: '2026-11-21', recorded_at: '2026-11-21T10:00:00+08:00', brand: '智界' },
};

// For business_date = 2026-11-22:
// - 2026-09 zero_week = 2026-11-08 (distance = -2, past W0) -> excluded
// - 2026-10 zero_week = 2026-11-15 (distance = -1, past W0) -> excluded
// - 2026-11 zero_week = 2026-11-22 (distance = 0, W0 boundary) -> included
// - 2026-12 zero_week = 2027-02-21 (distance = 13, W13 boundary) -> included
// - 2027-01 zero_week = 2027-02-28 (distance = 14, future) -> excluded
const report = {
  months: ['2026-09', '2026-10', '2026-11', '2026-12', '2027-01'],
  zero_weeks: ['2026-11-08', '2026-11-15', '2026-11-22', '2027-02-21', '2027-02-28'],
  model_counts: [2, 2, 2, 2, 2],
  decisions,
  rows: [{ kind: 'total', brand: '', model: '', scores: [null, null, null, null, null], actuals: [null, null, null, null, null], annual_score: null }],
  weeks: [
    {
      business_date: '2026-11-22',
      plans: [100, 200, 300, 400, 500],
      confirmed_counts: [2, 2, 2, 2, 2],
      decision_ids: [[1], [24], [25], [26], [30]],
    },
    {
      business_date: '2027-03-07',
      plans: [100, 200, 300, 400, 500],
      confirmed_counts: [2, 2, 2, 2, 2],
      decision_ids: [[1], [24], [25], [26], [30]],
    },
  ],
};

context.testReport = report;

// 1. Boundary check on matchWeekSources.
assert.deepEqual(
  Array.from(run('matchWeekSources(testReport.weeks[0], testReport.zero_weeks)')),
  [25, 26],
);
assert.deepEqual(
  Array.from(run('matchWeekSources(testReport.weeks[1], testReport.zero_weeks)')),
  [],
);

// 2. HTML table: sources cell keeps only scored-window decisions (#25, #26);
//    individual month cell tooltips still keep their own decisions (#1, #24, #25, #26, #30).
const html = run('matchWeekTable(testReport)');
const rows = [...html.matchAll(/<tr>([\s\S]*?)<\/tr>/g)].map(m => m[1]);
// rows[0] is thead; rows[1] is 2026-11-22; rows[2] is 2027-03-07
const sourceCell1 = rows[1].match(/<td class="match-sources">([\s\S]*?)<\/td>/)[1];
assert.match(sourceCell1, /#25/);
assert.match(sourceCell1, /#26/);
assert.doesNotMatch(sourceCell1, /#1\b/);
assert.doesNotMatch(sourceCell1, /#24\b/);
assert.doesNotMatch(sourceCell1, /#30\b/);

const monthTitles = [...rows[1].matchAll(/<td class="[^"]*" title="([^"]*)">/g)].map(m => m[1]);
assert.match(monthTitles[0], /#1/);
assert.match(monthTitles[1], /#24/);
assert.match(monthTitles[2], /W0.*#25/);
assert.match(monthTitles[3], /W13.*#26/);
assert.match(monthTitles[4], /#30/);

// 3. Week past W0 for every month renders "—".
const sourceCell2 = rows[2].match(/<td class="match-sources">([\s\S]*?)<\/td>/)[1];
assert.equal(sourceCell2, '—');

// 4. CSV export follows the same rule.
run('exportMatchingYear(testReport)');
assert.equal(exported.length, 1);
const csvRows = exported[0].rows;
const headerIdx = csvRows.findIndex(r => r[0] === '产品' && r[1] === 'WEEK');
assert.ok(headerIdx >= 0);
const sourceCol = csvRows[headerIdx].indexOf('计委结论');
const week1Export = csvRows[headerIdx + 1][sourceCol];
const week2Export = csvRows[headerIdx + 2][sourceCol];
assert.match(week1Export, /#25/);
assert.match(week1Export, /#26/);
assert.doesNotMatch(week1Export, /#1\b/);
assert.doesNotMatch(week1Export, /#24\b/);
assert.doesNotMatch(week1Export, /#30\b/);
assert.equal(week2Export, '');

console.log('PASS: weekly matching sources filter to 14-week scoring window in table and CSV export while keeping month tooltips.');
