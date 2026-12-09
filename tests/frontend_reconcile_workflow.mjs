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
  metrics:{sop_plan:'SOP计划量', monthly_stock:'月末库存'},
  period_cutoffs:{'2026-11':'2026-11-30 24:00','2027-01':'2027-01-31 24:00'},
  records:Array.from({length:101}, (_,i) => ({id:'record-'+i, source_id:'source', target_id:'model',
    metric:'sop_plan', period:'2026-11', quantity:100, status:'pending', confirmation_errors:[]})),
  result:{groups:[
    {target_id:'model', period:'2026-11', values:{sop_plan:912, monthly_stock:328}},
    {target_id:'model', period:'2027-01', values:{sop_plan:413, monthly_stock:415}},
    {target_id:'other', period:'2027-01', values:{sop_plan:214}},
  ], issues:[{id:'issue', title:'差异', detail:'测试差异', record_ids:[]}]},
};
const archived = {...detail, months:['2026-11'], period_cutoffs:undefined,
  metrics:{closing_stock:'期末库存'}, formulas:{expected_closing:{label:'计算期末库存',terms:['+closing_stock']}},
  result:{groups:[{target_id:'model',period:'2026-11',values:{closing_stock:81},balance:{expected_closing:80,difference:1}}],issues:[]}};
const page = createReconcilePage({host, api:async url => url.endsWith('/workspace') ? detail : url.includes('/weekly/') ? archived :
  {rounds:[], weekly_results:[{week_of:'2026-11-16'}], current_month:'2026-11', current_date:'2026-11-17'},
  serviceFetch:async()=>{throw new Error('Unexpected download');}, openDialog(){}, closeDialog(){},
  toast(message){throw new Error(message);}, esc:value=>String(value??''), fmt:value=>String(value??'—'),
  dateText:value=>value, isActive:()=>true, getOwner:()=>'', canWrite:()=>true, rememberOwner(){}});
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
console.log('PASS: reconciliation navigation, record selection, combined month and model filters, month-end cutoff and frozen stock results.');
