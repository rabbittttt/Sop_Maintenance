import assert from 'node:assert/strict';
import { extractRows, extractText, suggestMapping } from '../web/reconcile_ingest/index.mjs';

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
console.log('PASS: reconciliation text quantities and model-total Excel rows.');
