import assert from 'node:assert/strict';
import { extractRows, extractText, metricFromHeader, suggestMapping } from '../web/reconcile_ingest/index.mjs';
import { applyProfile, openImportDialog } from '../web/reconcile_ingest/dialog.mjs';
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
for (const [text, expected] of [
  ['2026年4月 500台', 500], ['4月 500台', 500], ['2026-04 120台',120],
  ['2026年4月', null], ['4月1日至4月15日 500台',null],
  ['0.07万',700], ['0.14万',1400], ['0.57万',5700], ['1.13万',11300],
  ['1.00001万',null], ['0.0001万',1], ['0.00010万',1],
]) {
  const [record] = extractText('问界M9 供应计划 ' + text,{...context,currentMonth:'2026-04'});
  assert.equal(record.quantity,expected,text);
}
assert.equal(extractText('周三例会 问界M9 2026年4月 供应计划 500台',context)[0].period,'2026-04');
const merged = [['车型','版本','月份','供应计划'],['M9','Max','2026-04',90],[null,'合计','2026-04',110]];
const mergedMap = {...suggestMapping(merged),merges:[{s:{r:1,c:0},e:{r:2,c:0}}]};
const mergedTotal = extractRows(merged,mergedMap,context);
assert.deepEqual(mergedTotal.map(r=>[r.model,r.variant,r.quantity]),[['M9','Max',90],['M9','',110]]);
assert.equal(extractRows(merged,mergedMap,{...context,scope:'detail'}).length,1);
assert.equal(extractRows(merged,suggestMapping(merged),context).length,1);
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
assert.deepEqual(amounts('monthly_stock'), [12,18]);
assert.equal(summary.filter(r => r.metric === 'opening_stock' || r.metric === 'closing_stock').length,0);
assert.ok(summary.filter(r => !r.metric).every(r => r.quantity === null));
assert.deepEqual(amounts('rep_forecast'), [35,55]);
assert.deepEqual(monthlyRecords(daily,today,'planned').filter(r=>r.metric==='supply_plan').map(r=>r.quantity),[30,70]);
assert.ok(summary.every(r=>r.granularity==='month'));
const earlyObservation = daily.find(r => r.metric==='monthly_stock' && r.period==='2026-11-01');
assert.equal(monthlyRecords([earlyObservation],today)[0].quantity,null);
const stockRows = [['车型','日期','库存'], ['R7','2026-11-30 12:00',10], ['R7','2026-11-30 23:30',15]];
const stockMapping = suggestMapping(stockRows);
const stockRecords = extractRows(stockRows, stockMapping, {...importContext,metric:stockMapping.suggestedMetric});
assert.equal(monthlyRecords(stockRecords,today)[0].quantity,15);
for (const invalid of [{quantity:null},{source_clock:'invalid'}]) {
  assert.equal(monthlyRecords([stockRecords[0], {...stockRecords[1], ...invalid}],today)[0].quantity,null);
}
assert.ok(monthlyRecords(stockRecords,today)[0].warnings.some(w => w.includes('23:30')));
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
const projected = extractText('车型：智界 R7 2027款，11月预计入库50辆',importContext);
assert.equal(historicalFlow(projected[0],today),true);
assert.equal(monthlyRecords(projected,today,'confirmed')[0].metric,'inbound_actual');
assert.equal(monthlyRecords(projected,today,'planned')[0].metric,'sop_plan');
assert.equal(monthlyRecords(projected,today,'planned')[0].original_metric,'inbound_forecast');
const future = extractText('车型：智界 R7 2027款，2027年1月预计入库50辆',importContext);
assert.equal(historicalFlow(future[0],today),false);
assert.equal(monthlyRecords(future,today)[0].metric,'sop_plan');
const sop = extractText('车型：智界 R7 2027款，11月SOP计划50辆',importContext);
assert.equal(historicalFlow(sop[0],today),false);
for (const label of ['期初库存','库存调整','在途库存']) {
  const old = extractText('车型：智界 R7 2027款，11月' + label + '10辆',importContext);
  assert.deepEqual(monthlyRecords(old,today),[]);
}
for (const label of ['库存','库存量','库存（辆）','库存为100辆','期末库存量']) {
  assert.equal(metricFromHeader(label), 'monthly_stock', label);
}
for (const label of ['库存周转天数','库存金额（元）','月末库存周转率','月末库存为100天']) {
  assert.equal(metricFromHeader(label),'',label);
  const records = extractText('车型：智界 R7 2027款，11月' + label + '30', {metrics:{monthly_stock:'月末库存'},...importContext});
  assert.ok(records.every(r => r.metric !== 'monthly_stock'), label);
}
assert.equal(metricFromHeader('月初实际入库'),'inbound_actual');
assert.equal(metricFromHeader('周末供应计划'),'supply_plan');
const oldLayout = [['车型','日期','期初库存','期末库存','供应计划'],['R7','2026-11-30',30,42,17]];
const oldSheet = {rows:oldLayout}, labels = {monthly_stock:'月末库存', supply_plan:'供应计划'};
const stockSuggestion = suggestMapping(oldLayout, labels);
assert.equal(stockSuggestion.columns.quantity, 3);
const oldProfile = {layout:'long',columns:{model:0,period:1,quantity:2},periodColumns:[],metric:'opening_stock'};
const restored = applyProfile(oldSheet,stockSuggestion,labels,oldProfile);
assert.equal(restored.columns.quantity,3);
assert.equal(extractRows(oldLayout,restored,importContext)[0].quantity,42);
const chosen = applyProfile(oldSheet,stockSuggestion,labels,{...oldProfile,columns:{...oldProfile.columns,quantity:4}});
assert.equal(chosen.suggestedMetric,'supply_plan');
assert.equal(extractRows(oldLayout,chosen,importContext)[0].quantity,17);
const retiredOnly = oldLayout.map(row => row.slice(0,3));
assert.deepEqual(extractRows(retiredOnly,suggestMapping(retiredOnly),importContext),[]);
const turnover = [['车型','日期','库存周转天数','月末库存'],oldLayout[1].slice(0,4)];
const turnoverProfile = {...oldProfile,metric:'monthly_stock'};
assert.equal(applyProfile({rows:turnover},suggestMapping(turnover),labels,turnoverProfile).columns.quantity,3);

const handlers = {};
const fields = new Map();
const host = {isConnected:true, querySelector:selector=>fields.get(selector) || null, addEventListener(event, fn){handlers[event] = fn;}};
const dialog = {open:true, querySelector:selector=>selector === '[data-reconcile-import]' ? host : null,
  addEventListener(){}};
globalThis.document = {querySelector:()=>dialog};
const dialogOptions = {openDialog(){}, closeDialog(){}, esc:String, metrics:labels, ownerReadOnly:true, owner:'测试',
  currentMonth:'2026-12',currentDate:'2026-12-10', getRound:async()=>({id:'workspace',revision:1}), toast(){}};
openImportDialog(dialogOptions);
const importKinds = [...host.innerHTML.matchAll(/data-import-kind="([^"]+)"/g)].map(match=>match[1]);
assert.deepEqual(importKinds,['excel','text','image','backup']);
assert.match(host.innerHTML,/data-import-kind="excel" aria-pressed="true"/);
assert.match(host.innerHTML,/name="as-of" type="date" value="2026-12-10"/);
for (const [kind, expected] of [['text','消息原文'],['image','截图文件'],['backup','旧版 JSON 备份'],['excel','本地 Excel / CSV']]) {
  handlers.click({target:{closest:()=>({dataset:{importKind:kind}})}});
  assert.ok(host.innerHTML.includes(expected));
  assert.equal(host.innerHTML.includes('name="as-of"'),kind !== 'backup');
}
for (const asOf of [undefined, '2026-12-02', '']) {
  fields.clear();
  const submitted = Promise.withResolvers();
  openImportDialog({...dialogOptions, async api(url,body){
    assert.equal(url,'/api/reconcile/workspace/import');
    return {asOf:body.source.as_of, added_sources:1, added_records:0};
  }, onImported(result){submitted.resolve(result.asOf);}});
  handlers.click({target:{closest:()=>({dataset:{importKind:'text'}})}});
  fields.set('[name="raw-text"]',{value:'车型：智界 R7，2027年1月供应计划50辆'});
  if (asOf !== undefined) fields.set('[name="as-of"]',{value:asOf});
  handlers.submit({preventDefault(){}});
  assert.equal(await submitted.promise, asOf ?? '2026-12-10');
}
delete globalThis.document;
console.log('PASS: reconciliation text quantities and model-total Excel rows.');
