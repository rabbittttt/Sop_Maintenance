import assert from 'node:assert/strict';
import {createReconcilePage} from '../web/reconcile.mjs';

const listeners = {}, controls = new Map();
let markup = '', checks = [];
const host = {
  addEventListener(type, callback) { listeners[type] = callback; },
  set innerHTML(value) {
    markup = value;
    checks = [...value.matchAll(/<input type="checkbox" data-rec-select="([^"]+)"[^>]*>/g)]
      .map(match => ({dataset:{recSelect:match[1]}, checked:match[0].includes(' checked')}));
    controls.clear();
    for (const match of value.matchAll(/<button[^>]*data-rec="([^"]+)"[^>]*>(.*?)<\/button>/g)) {
      controls.set(match[1], {textContent:match[2], disabled:match[0].includes(' disabled'), focus(){}});
    }
    const count = value.match(/data-rec-selected-count[^>]*>([^<]+)/)?.[1];
    if (count) controls.set('count', {textContent:count});
  },
  get innerHTML() { return markup; },
  querySelector(selector) {
    if (selector === '[data-rec-selected-count]') return controls.get('count');
    return controls.get(selector.match(/data-rec="([^"]+)"/)?.[1]) || {focus(){}};
  },
  querySelectorAll(selector) {
    if (selector === '[data-rec-select]') return checks;
    return [...selector.matchAll(/data-rec="([^"]+)"/g)].map(match => controls.get(match[1])).filter(Boolean);
  },
};
const detail = {id:'workspace', name:'当前资料', months:['2026-11','2027-01'],
  sources:[{id:'source', type:'excel', name:'资料.xlsx', owner:'测试', created_at:'2026-11-17'}],
  targets:[{id:'model', label:'智界 R7 2027款'},{id:'other', label:'另一车型'}],
  metrics:{sop_plan:'SOP计划量', monthly_stock:'月末库存', demand_plan:'要货计划', rep_forecast:'计划代表预测销量', locked_orders:'交车锁单量'},
  formulas:{
    official_forecast_bias:{label:'官方销量预测偏差',terms:['+demand_plan','-locked_orders'],basis:'pre_month_weekly'},
    rep_forecast_bias:{label:'代表销量预测偏差',terms:['+rep_forecast','-locked_orders'],basis:'pre_month_weekly'},
    rep_sop_gap:{label:'代表要货与SOP差额',terms:['+rep_forecast','-sop_plan']},
  },
  period_cutoffs:{'2026-11':'2026-11-30 24:00','2027-01':'2027-01-31 24:00'},
  records:Array.from({length:101}, (_,i) => ({id:'record-'+i, source_id:'source', target_id:'model',
    metric:'sop_plan', period:'2026-11', quantity:100, status:'pending', confirmation_errors:[]})),
  result:{groups:[
    {target_id:'model', period:'2026-11', values:{sop_plan:912, monthly_stock:328},
     calculated:{official_forecast_bias:0, rep_forecast_bias:-12, rep_sop_gap:57},
     forecast_basis:{rep_forecast_bias:{week_of:'2026-10-26',forecast:300}}},
    {target_id:'model', period:'2027-01', values:{sop_plan:413, monthly_stock:415}},
    {target_id:'other', period:'2027-01', values:{sop_plan:214}},
  ], issues:[{id:'issue', title:'差异', detail:'测试差异', record_ids:[]}]},
};
const archived = {...detail, months:['2026-11'], period_cutoffs:undefined,
  metrics:{closing_stock:'期末库存'}, formulas:{expected_closing:{label:'计算期末库存',terms:['+closing_stock']}},
  result:{groups:[{target_id:'model',period:'2026-11',values:{closing_stock:81},balance:{expected_closing:80,difference:1}}],issues:[]}};
const monthlyUrl = '/api/reconcile/monthly/2026-11';
let month = {...detail,id:'2026-11',month_of:'2026-11',status:'pending',revision:5,review_token:'draft-A',created_at:'2026-12-01'};
let writes = true, dialog = '', savedRules, finalizeRequests = [], notices = [], submits = {};
const page = createReconcilePage({host, api:async (url, body) => {
  if (url.endsWith('/workspace')) return detail;
  if (url.endsWith('/workspace/metrics')) { savedRules = body; return detail; }
  if (url.includes('/weekly/')) return archived;
  if (url === monthlyUrl) return structuredClone(month);
  if (url === monthlyUrl + '/finalize') {
    finalizeRequests.push(body);
    if (body.review_token !== month.review_token) throw Object.assign(new Error('草案已变更'), {status:409});
    month = {...month,status:'final',finalized_by:body.owner,finalized_at:'2026-12-02'};
    return month;
  }
  assert.equal(url, '/api/reconcile');
  return {rounds:[], weekly_results:[{week_of:'2026-11-16'}], monthly_results:[{month:month.month_of,status:month.status}],
    current_month:'2026-12',current_date:'2026-12-02'};
}, serviceFetch:async()=>{throw new Error('Unexpected download');},
  openDialog(html){dialog=html;submits={};}, closeDialog(){dialog='';}, toast(message){notices.push(message);},
  esc:value=>String(value??''), fmt:value=>String(value??'—'), dateText:value=>value, isActive:()=>true,
  getOwner:()=>'测试员',canWrite:()=>writes,rememberOwner(){}});
const click = async (rec, id='') => listeners.click({target:{closest:()=>({dataset:{rec,id}})}});
const change = async (recChange, value) => listeners.change({target:{dataset:{recChange},value}});
await page.load();
assert.doesNotMatch(markup, /新建批次|data-rec-change="month"/);
assert.match(markup, /2026-11-16 周报/);
assert.match(markup, /data-rec="export"/,'Export is available before entering results.');
assert.ok(markup.indexOf('异常核对') < markup.indexOf('对账结果'),'Exceptions precede final results.');
await click('view','records');
await click('select-page');
assert.equal(controls.get('count').textContent,'已选 100');
assert.equal(controls.get('select-page').textContent,'取消本页');
await click('next');
await click('select-page');
assert.equal(controls.get('count').textContent,'已选 101');
await click('select-page');
assert.equal(controls.get('count').textContent,'已选 100','Deselecting this page preserves selection on the previous page.');
await click('clear-selection');
assert.equal(controls.get('count').textContent,'已选 0');
assert.equal(controls.get('confirm-selected').disabled,true);
detail.records.forEach(record => { record.status = 'confirmed'; });
await page.load();
assert.match(markup, /data-id="issues"[^>]*>核对异常/,'After all confirmations the next action opens unresolved exceptions.');
await click('view','results');
assert.match(markup, /官方销量预测偏差/);
assert.match(markup, /代表销量预测偏差/);
assert.match(markup, /代表要货与SOP差额/);
assert.match(markup, /-12<small>预测基准 2026-10-26 周报/);
assert.match(markup, /class="rec-number">0<\/td>/);
assert.match(markup, /<option value="" selected>全部月份<\/option>/);
await change('result-month','2027-01');
assert.match(markup, /2027-01-31 24:00/);
assert.doesNotMatch(markup, /2026-11-30 24:00|>912</);
await change('result-target','other');
assert.match(markup, />214</);
assert.doesNotMatch(markup, />413</);
await click('result-filter','stock');
assert.match(markup, /当前筛选下暂无对账数据/);
await change('result-target','');
assert.match(markup, /月末库存/);
assert.match(markup, />415</);
assert.doesNotMatch(markup, /计算期末库存|库存差额|>328</);
await change('result-month','');
assert.match(markup, />328</);
await change('result-month','2027-01');
await change('report','weekly/2026-11-16');
assert.match(markup, /<option value="" selected>全部月份<\/option>/);
assert.match(markup, /计算期末库存/);
assert.match(markup, />80</);
assert.doesNotMatch(markup, /统计截止/);
assert.doesNotMatch(markup, /官方销量预测偏差|代表要货与SOP差额/);
await change('report','monthly/2026-11');
assert.match(markup, /<optgroup label="月末对账">/);
assert.equal(controls.get('metrics').disabled, true);
assert.equal(controls.get('finalize').disabled, false);
await click('supplement');
assert.match(markup, /<option value="workspace" selected>/);
assert.equal(controls.get('import').disabled, false);

const ruleRow = (key,label,expression) => ({dataset:{rule:key},querySelector:selector => ({
  value:selector === '[data-label]' ? label : expression,
})});
const form = {
  addEventListener(type,handler){submits[type]=handler;},closest(){return null;},querySelector(){return null;},
  querySelectorAll(selector){
    if (selector.startsWith('#rec-base')) return Object.entries(detail.metrics).map(([key,label])=>ruleRow(key,label));
    if (selector.startsWith('#rec-formulas')) return Object.entries(detail.formulas).map(([key,rule])=>
      ruleRow(key,rule.label,rule.basis ? '历史周报' : '计划代表预测销量 - SOP计划量'));
    return [];
  },
};
const errorField = {textContent:''};
form.querySelector = selector => selector === '.field-error' ? errorField : null;
globalThis.document = {getElementById:() => form};
globalThis.FormData = class extends Map {constructor(){super([['owner','测试员']]);}};
const submit = async () => submits.submit({preventDefault(){}});
await click('metrics');
assert.match(dialog, /月前周报的要货计划 - 交车锁单量" readonly/);
await submit();
assert.deepEqual(savedRules.formulas, detail.formulas);
await change('report','monthly/2026-11');
writes = false;
await click('retry');
assert.equal(controls.get('finalize').disabled, true);
assert.equal(controls.get('supplement').disabled, true);
writes = true;
await click('retry');
const originalNow = Date.now;
let now = originalNow();
Date.now = () => now;
month = {...month, review_token:'draft-before-A',
  result:{...month.result,groups:[{target_id:'model',period:'2026-11',values:{sop_plan:857}}]}};
await page.pollDraft();
assert.doesNotMatch(markup, />857</, 'Background checks are throttled.');
now += 61_000;
await page.pollDraft(() => false);
assert.doesNotMatch(markup, />857</, 'A dialog opened during the request keeps the reviewed page in place.');
now += 61_000;
await page.pollDraft();
assert.match(markup, />857</, 'A visible pending report receives live data.');
Date.now = originalNow;
await click('finalize');
assert.match(dialog, /此操作不可撤销/);
assert.match(dialog, /1 项异常/);
month = {...month,revision:6,review_token:'draft-B'};
await submit();
assert.deepEqual(finalizeRequests, [{owner:'测试员',revision:5,review_token:'draft-before-A'}]);
assert.equal(dialog,'');
assert.match(notices.at(-1), /复核最新结果/);
await click('finalize');
await submit();
assert.deepEqual(finalizeRequests[1], {owner:'测试员',revision:6,review_token:'draft-B'});
assert.match(markup, /已定稿/);
assert.match(markup, /定稿于 2026-12-02 · 测试员/);
assert.equal(controls.has('supplement'), false);
assert.equal(controls.has('finalize'), false);
console.log('PASS: reconciliation navigation, filters, historical results, forecast formulas and monthly draft review/finalization.');
