import assert from 'node:assert/strict';
import { extractRows, extractText, suggestMapping } from '../web/reconcile_ingest/index.mjs';
import { historicalFlow, monthlyRecords } from '../web/reconcile_ingest/monthly.mjs';

const context = {metric:'supply_plan', period:'2026-11', granularity:'month', scope:'total'};
for (const text of ['车型：智界 R7 2027款，2,600辆', '车型：智界 R7 2027款，供应计划2,600辆']) {
  const records = extractText(text, context);
  assert.equal(records.length, 1);
  assert.equal(records[0].model, '智界 R7 2027款');
  assert.equal(records[0].quantity, 2600);
  assert.equal(records[0].metric, 'supply_plan');
}
for (const text of ['车型：智界 R7 2027款，2,600辆和700辆', '车型：智界 R7 2027款 ≥2600辆']) {
  assert.ok(extractText(text, context).every(record => record.quantity == null));
}
for (const [label, metric] of [['实际销量', 'locked_orders'], ['要货计划', 'demand_plan'], ['外采量', 'custom_purchase']]) {
  const metrics = {locked_orders:'交车锁单量', demand_plan:'要货计划', custom_purchase:'外采量'};
  const records = extractText('车型：智界 R7 2027款，' + label + '50辆', {...context, metrics});
  assert.equal(records[0].metric, metric);
  assert.equal(records[0].quantity, 50);
}
const rows = [['车型', '版本', '月份', '供应计划'], ['R7 2027款', '合计', '2026-11', 2600]];
const mapping = suggestMapping(rows);
const totals = extractRows(rows, mapping, context);
assert.equal(totals.length, 1);
assert.equal(totals[0].variant, '');
assert.equal(totals[0].quantity, 2600);
assert.deepEqual(extractRows(rows, mapping, {...context, scope:'detail'}), []);
const today = '2026-12-09';
const dailySheet = [
  ['车型', '指标', '2026-11-01', '2026-11-30', '2026-12-01', '2026-12-31'],
  ['R7', '供应计划', 10, 20, 30, 40],
  ['R7', '期初库存', 5, 12, 12, 18],
  ['R7', '期末库存', 5, 12, 12, 18],
  ['R7', '计划代表预测销量', 15, 20, 25, 30],
];
const importContext = {currentMonth:today.slice(0,7), scope:'total'};
const daily = extractRows(dailySheet, suggestMapping(dailySheet), importContext);
assert.equal(daily.filter(row => historicalFlow(row,today)).length, 3);
const summary = monthlyRecords(daily,today,'confirmed');
const amounts = metric => summary.filter(r => r.metric === metric).map(r => r.quantity);
assert.deepEqual(amounts('supply_actual'), [30,30]);
assert.deepEqual(amounts('supply_plan'), [40]);
assert.deepEqual(amounts('opening_stock'), [5,12]);
assert.deepEqual(amounts('closing_stock'), [12,18]);
assert.deepEqual(amounts('rep_forecast'), [35,55]);
assert.deepEqual(monthlyRecords(daily,today,'planned').filter(r=>r.metric==='supply_plan').map(r=>r.quantity),[30,70]);
assert.ok(summary.every(r=>r.granularity==='month'));
const lateOpening = daily.find(r => r.metric==='opening_stock' && r.period==='2026-11-30');
assert.equal(monthlyRecords([lateOpening],today)[0].quantity,null);
const firstDay = daily[0];
assert.equal(monthlyRecords([firstDay, firstDay],today,'confirmed')[0].quantity,null);
const reported = {...firstDay, period:'2026-11', granularity:'month', quantity:30};
const mixed = monthlyRecords([reported, firstDay, daily[1]],today,'confirmed');
assert.equal(mixed.length,1);
assert.equal(mixed[0].quantity,30);
assert.ok(mixed[0].original_text.includes('2026-11-30'));
const dated = extractText('车型：智界 R7 2027款，11月要货计划50辆',importContext);
assert.equal(dated[0].period,'2026-11');
const undated = extractText('车型：智界 R7 2027款，实际入库50辆',importContext);
assert.equal(monthlyRecords(undated,today)[0].period,'');
assert.equal(historicalFlow(undated[0],today),false);
console.log('PASS: reconciliation text quantities and model-total Excel rows.');
