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
  targets:[{id:'model', label:'智界 R7 2027款'},{id:'other', label:'另一车型'},{id:'orphan-model',label:'待核车型'}],
  metrics:{sop_plan:'SOP计划量', monthly_stock:'月末库存', demand_plan:'要货计划', rep_forecast:'计划代表预测销量', locked_orders:'交车锁单量', supply_plan:'供应计划'},
  formulas:{
    plan_change:{label:'计划量改动',terms:['+sop_plan'],basis:'committee_plans'},
    supply_gap:{label:'供应缺口',terms:['+sop_plan','-supply_plan']},
    official_forecast_bias:{label:'官方销量预测偏差',terms:['+demand_plan','-locked_orders'],basis:'pre_month_weekly'},
    rep_forecast_bias:{label:'代表销量预测偏差',terms:['+rep_forecast','-locked_orders'],basis:'pre_month_weekly'},
    rep_sop_gap:{label:'代表要货与SOP差额',terms:['+rep_forecast','-sop_plan']},
  },
  period_cutoffs:{'2026-11':'2026-11-30 24:00','2027-01':'2027-01-31 24:00'},
  records:Array.from({length:101}, (_,i) => ({id:'record-'+i, source_id:'source', target_id:'model',
    metric:'sop_plan', period:'2026-11', quantity:100, status:'pending', confirmation_errors:[]})),
  baseline_records:[
    {id:'unmatched-stock', target_id:'orphan-model', period:'2026-12', metric:'monthly_stock'},
    {id:'unmatched-stock', target_id:'other', period:'2027-02', metric:'monthly_stock'},
  ],
  result:{groups:[
    {key:'model-nov', target_id:'model', period:'2026-11', values:{sop_plan:912, monthly_stock:328},
     current_sop_plan:912,
     plan_change:{
       two_months_prior_l1:{month:'2026-09',level:1,meeting_date:'2026-09-18',plan:900,delta:12},
       previous_month_l1:{month:'2026-10',level:1,meeting_date:'2026-10-23',plan:912,delta:0},
       current_month_latest:{month:'2026-11',level:3,meeting_date:'2026-11-13',plan:null,delta:null},
     },
     time_slices:{sop_plan:{as_of:'2026-11-16',slices:[{as_of:'2026-11-16',quantity:912}]},
       monthly_stock:{as_of:'2026-11-16',slices:[{as_of:'2026-11-16',quantity:328},
       {as_of:'2026-11-08',quantity:0},{as_of:null,quantity:null,conflict:true,
         observations:[{source_id:'source',source_ref:'库存A2',quantity:53},{source_id:'baseline',source_ref:'原基准',quantity:54}]}]}},
     calculated:{official_forecast_bias:0, rep_forecast_bias:-12, rep_sop_gap:57},
     forecast_basis:{rep_forecast_bias:{week_of:'2026-10-26',forecast:300}}},
    {target_id:'model', period:'2027-01', values:{sop_plan:413, monthly_stock:415}},
    {target_id:'other', period:'2027-01', values:{sop_plan:214}},
  ], issues:[{id:'plan-issue',group_key:'model-nov',title:'计划值冲突',detail:'两份计划不一致',record_ids:['record-0']},
    {id:'stock-issue',group_key:null,title:'库存缺项',detail:'原始库存记录缺少库区',record_ids:['unmatched-stock']},
    {id:'unknown-issue',group_key:null,title:'未识别记录',detail:'原始期间未知',record_ids:[]}]},
};
const archived = {...detail, months:['2026-11'], period_cutoffs:undefined,
  metrics:{closing_stock:'期末库存'}, formulas:{expected_closing:{label:'计算期末库存',terms:['+closing_stock']}},
  result:{groups:[{target_id:'model',period:'2026-11',values:{closing_stock:81},balance:{expected_closing:80,difference:1}}],issues:[]}};
const monthlyUrl = '/api/reconcile/monthly/2026-11';
let month = {...detail,id:'2026-11',month_of:'2026-11',status:'pending',revision:5,review_token:'draft-A',created_at:'2026-12-01'};
let writes = true, dialog = '', savedRules, finalizeRequests = [], notices = [], submits = {};
let emptyWorkspace = true, manualSnapshot, storedName, saveRequests = [], earlierSaves = [];
let observationRequest, observationCalls = 0, batchUnavailable = false;
const page = createReconcilePage({host, api:async (url, body) => {
  if (url === '/api/reconcile/lock-progress') {
    assert.equal(body, undefined);
    return {month:'2026-06', months:['2026-06','2026-05'], through:'2026-06-23', rows:[
      {id:'a', label:'车型甲', plan:3000, locked:1800, cutoff:'2026-06-20', lag_days:3, gap:1200,
        remaining_days:10, required_daily:120, attainment:0.6, avg7:90, avg28:95, projection:[2700,2750],
        history:{samples:0, probability:null, reason:'可比月内进度样本不足 12 个'}},
      {id:'b', label:'车型乙', plan:0, locked:8, cutoff:'2026-06-23', gap:-8, remaining_days:7,
        required_daily:0, attainment:null, avg7:1, avg28:null, projection:[15]},
    ]};
  }
  if (url.startsWith('/api/reconcile/workspace/observations?')) {
    assert.equal(url, '/api/reconcile/workspace/observations?target=model&period=2026-11&metric=sop_plan&location=');
    observationCalls++;
    return observationRequest();
  }
  if (url.endsWith('/workspace')) return emptyWorkspace ? {...detail,sources:[],records:[],result:{groups:[],issues:[]}} : detail;
  if (url.endsWith('/workspace/metrics')) { savedRules = body; detail.alert_thresholds = body.alert_thresholds; return detail; }
  if (url === '/api/reconcile/manual') {
    saveRequests.push(body);
    if (!manualSnapshot) {
      manualSnapshot = structuredClone({...detail,id:'example'});
      storedName = body.name;
      throw new Error('响应中断，请重试');
    }
    assert.deepEqual(body, saveRequests[0], 'Retry uses the same request and saves one snapshot.');
    return {id:'example'};
  }
  if (url === '/api/reconcile/manual/example') return manualSnapshot;
  if (url.includes('/weekly/')) return archived;
  if (url === monthlyUrl) return structuredClone(month);
  if (url === monthlyUrl + '/finalize') {
    finalizeRequests.push(body);
    if (body.review_token !== month.review_token) throw Object.assign(new Error('草案已变更'), {status:409});
    month = {...month,status:'final',finalized_by:body.owner,finalized_at:'2026-12-02'};
    return month;
  }
  assert.equal(url, '/api/reconcile');
  if (batchUnavailable) throw new Error('批次读取失败');
  if (emptyWorkspace) return {rounds:[],current_date:'2026-12-02'};
  return {rounds:[], weekly_results:[{week_of:'2026-11-16'}], monthly_results:[{month:month.month_of,status:month.status}],
    manual_results:manualSnapshot ? [{id:'example',name:storedName,created_at:'2026-12-02 09:01:05'},...earlierSaves] : [],
    current_month:'2026-12',current_date:'2026-12-02'};
}, serviceFetch:async()=>{throw new Error('Unexpected download');},
  openDialog(html){dialog=html;submits={};}, closeDialog(){dialog='';}, toast(message){notices.push(message);},
  esc:value=>String(value??''), fmt:value=>String(value??'—'), dateText:value=>value, isActive:()=>true,
  getOwner:()=>'测试员',canWrite:()=>writes,rememberOwner(){}});
const click = async (rec, id='') => listeners.click({target:{closest:()=>({dataset:{rec,id}})}});
const change = async (recChange, value) => listeners.change({target:{dataset:{recChange},value,checked:value === true}});
const pendingBatch = page.load();
assert.match(markup, /正在读取对账/);
assert.match(markup, /data-rec="mode" data-id="progress"/);
await click('mode','progress');
await pendingBatch;
assert.match(markup, /剩余日均所需">120<\/td>/);
batchUnavailable = true;
await click('mode','batch');
assert.match(markup, /批次读取失败/);
await click('mode','progress');
await page.load();
assert.match(markup, /剩余日均所需">120<\/td>/);
batchUnavailable = false;
await click('mode','batch');
assert.match(markup, /当前筛选下暂无对账数据/);
assert.equal(controls.get('save-batch').disabled,false);
assert.match(markup, /class="rec-actions"><button[^>]*primary[^>]*data-rec="import"[^>]*>资料导入<\/button><button[^>]*data-rec="export"[^>]*>导出 Excel<\/button><details class="rec-more"><summary[^>]*>更多<\/summary><div class="rec-menu"><button[^>]*data-rec="metrics"[^>]*>指标维护<\/button><button[^>]*data-rec="summary"[^>]*>例会摘要<\/button><button[^>]*data-rec="save-batch"[^>]*>保存当前对账批次<\/button><\/div><\/details><\/div>/);
assert.ok(markup.indexOf('id="rec-tab-sources"') < markup.indexOf('id="rec-tab-records"') &&
  markup.indexOf('id="rec-tab-records"') < markup.indexOf('id="rec-tab-results"'), 'Tabs follow the import, confirm, result order.');
assert.match(markup, /<span class="badge blue">实时资料<\/span><span>覆盖 2026-11 至 2027-01<\/span>/);
assert.match(markup, /id="rec-tab-results"[^>]*aria-selected="true"/);
assert.match(markup, /data-id="all" aria-pressed="true"/);
const resultPanel = markup.slice(markup.indexOf('id="rec-panel"'));
assert.equal((resultPanel.match(/data-rec="result-filter"/g) || []).length, 4);
assert.match(resultPanel, /全部指标.*计划与锁单.*计划与供应.*库存.*仅看异常.*显示空指标.*当前筛选下暂无对账数据/);
assert.doesNotMatch(resultPanel, /data-rec-change="(?:report|result-month|result-target)"/);
assert.match(markup, /data-rec="mode" data-id="batch" aria-pressed="true">批次对账/);
assert.match(markup, /data-rec="mode" data-id="progress" aria-pressed="false">月末锁单/);
assert.equal((markup.match(/class="rec-step"/g) || []).length, 3);
assert.doesNotMatch(markup, /rec-tab-progress/);
await click('mode','progress');
assert.match(markup, /data-id="progress" aria-pressed="true"/);
assert.doesNotMatch(markup, /rec-steps|data-rec-change="report"|data-rec="import"/);
assert.match(markup, /截至 2026-06-20 · 滞后 3 天/);
assert.match(markup, /剩余日均所需">120<\/td>/);
assert.match(markup, /还差 1,200/);
assert.match(markup, /60.0%/);
assert.match(markup, /2,700 – 2,750/);
assert.match(markup, /样本不足/);
assert.doesNotMatch(markup, /达标概率|NaN|Infinity/);
await change('lock-target','b');
assert.match(markup, /超出 8/);
assert.match(markup, /达成率">—<\/td>/);
assert.doesNotMatch(markup, /还差 1,200/);
await click('mode','batch');
assert.match(markup, /id="rec-tab-results"[^>]*aria-selected="true"/);
await click('view','sources');
assert.match(markup, /暂无导入资料/);
assert.doesNotMatch(markup, /data-rec="result-filter"|rec-filter-checks/);
assert.equal((markup.match(/data-rec="import"/g) || []).length,1);
emptyWorkspace = false;
await page.load({showResults:true});
assert.doesNotMatch(markup, /class="rec-stats"|最近资料日期|对账车型/);
assert.doesNotMatch(markup, /data-rec-change="month"/);
assert.match(markup, /2026-11-16 周报/);
assert.match(markup, /data-rec="export"/,'Export is available before entering results.');
assert.doesNotMatch(markup, /rec-tab-issues|异常核对/);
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
assert.match(markup, /data-rec="show-issues"[^>]*>查看异常结果/);
await click('show-issues');
assert.match(markup, /data-rec-change="only-issues" checked/);
assert.match(markup, /计划值冲突/);
assert.match(markup, /库存缺项/);
assert.match(markup, /未识别记录/);
assert.doesNotMatch(markup, />413<|>214</);
await change('result-month','2026-12');
await change('result-target','orphan-model');
await click('result-filter','stock');
assert.match(markup, /库存缺项/);
assert.doesNotMatch(markup, /计划值冲突|未识别记录/);
await change('result-month','2027-02');
await change('result-target','other');
assert.match(markup, /库存缺项/, 'Both records sharing an evidence ID can be found through their own month and vehicle.');
await change('result-month','');
await change('result-target','orphan-model');
const corrected = detail.baseline_records.shift();
await page.load();
assert.match(markup, /<option value="" selected>全部车型及版本/, 'Refreshing after the selected vehicle loses its last row clears the stale filter.');
assert.match(markup, /库存缺项/);
detail.baseline_records.unshift(corrected);
await page.load();
await change('result-month','2026-12');
await change('result-target','orphan-model');
await click('result-filter','locks');
assert.match(markup, /当前筛选下暂无异常/);
await change('result-target','model');
await change('result-month','2026-11');
assert.match(markup, /计划值冲突/);
await click('result-filter','stock');
assert.doesNotMatch(markup, /计划值冲突/);
await page.load({showResults:true});
assert.doesNotMatch(markup, /data-rec-change="only-issues" checked/);
assert.match(markup, /title="官方销量预测偏差 = 月前周报的要货计划 − 交车锁单量">官方销量预测偏差<span class="rec-tag">计算<\/span><\/th>/);
assert.match(markup, />代表销量预测偏差<span class="rec-tag">计算</);
assert.match(markup, /title="代表要货与SOP差额 = 计划代表预测销量 − SOP计划量">代表要货与SOP差额<span class="rec-tag">计算</);
assert.match(markup, /title="供应缺口 = SOP计划量 − 供应计划">供应缺口<span class="rec-tag">计算</);
assert.match(markup, /data-id="0:rep_forecast_bias"[^>]*title="预测基准 2026-10-26 周报">-12</);
assert.match(markup, /data-id="0:official_forecast_bias"[^>]*>0</);
assert.match(markup, /<option value="" selected>全部月份<\/option>/);
assert.match(markup, /<th scope="col" class="rec-col-period">2026-11<small>2026-11-30 24:00<\/small><\/th><th scope="col" class="rec-col-period">2027-01/,
  'Months are columns, in order, with their cutoffs.');
assert.match(markup, /<th scope="rowgroup" rowspan="\d+" class="rec-col-model">智界 R7 2027款<\/th>/);
assert.match(markup, />较两个月前一级计委<span class="rec-tag">计算</);
assert.match(markup, />较上月一级计委<span class="rec-tag">计算</);
assert.match(markup, />较本月最近一次计委<span class="rec-tag">计算</, 'Calculated metrics stay visible even before they have values.');
assert.doesNotMatch(markup, />供应计划<\/th>/, 'Empty base metrics stay hidden by default.');
assert.match(markup, /class="rec-number rec-delta-up"><button[^>]*data-id="0:sop_plan"[^>]*>\+12</);
assert.match(markup, /class="rec-number rec-delta-flat"><button[^>]*data-id="0:sop_plan"[^>]*>0</);
assert.match(markup, /<td class="rec-void"><\/td>/, 'A model without data for a month leaves an inert cell.');
assert.doesNotMatch(markup, /<summary>|data-observe-metric/, 'Detail moved out of the table cells.');
const detailRoot = {listeners:{}, addEventListener(type, handler) { this.listeners[type] = handler; }, querySelector:() => null};
globalThis.document = {querySelector:selector => selector === '.rec-detail' ? detailRoot : null};
await click('cell', '0:sop_plan');
assert.match(dialog, /<h2>智界 R7 2027款<\/h2><div class="rec-count">2026-11 · 全部仓库 · 截止 2026-11-30 24:00<\/div>/);
assert.match(dialog, /两个月前一级计委<small>会议日 2026-09-18 · 一级计委<\/small><\/span><strong class="rec-delta-up">\+12<\/strong><small>本次 912 − 结论 900/);
assert.match(dialog, /上月一级计委<small>会议日 2026-10-23 · 一级计委<\/small><\/span><strong class="rec-delta-flat">0</);
assert.match(dialog, /本月最近一次计委<small>会议日 2026-11-13 · 三级计委<\/small><\/span><strong class="rec-delta-flat">—</);
assert.match(dialog, /<h3>取数日期 2026-11-16<\/h3>/);
assert.match(dialog, /data-observe-metric="sop_plan" data-observe-group="model-nov"/);
assert.match(dialog, /data-rec-cell-issue="plan-issue"[^>]*>计划值冲突/);
await click('cell', '0:monthly_stock');
assert.match(dialog, /2026-11-08 · 0/);
assert.match(dialog, /日期未注明 · —/);
assert.match(dialog, /资料.xlsx · 库存A2 · 53/);
assert.match(dialog, /SOP 基准 · 原基准 · 54/);
assert.doesNotMatch(dialog, /data-observe-metric/);
assert.doesNotMatch(markup, /data-id="0:locked_orders"/);
await change('show-empty', true);
assert.match(markup, /data-id="0:locked_orders"/);
assert.match(markup, />供应计划<\/th>/);
await click('cell', '0:locked_orders');
assert.match(dialog, /data-observe-metric="locked_orders"/, 'A system metric can show history even without a current value.');
await change('show-empty', false);
const tick = () => new Promise(resolve => setTimeout(resolve));
const observationPanel = {};
const detailBox = {isConnected:true,dataset:{observeMetric:'sop_plan',observeGroup:'model-nov'},
  querySelector:()=>observationPanel};
detailBox.closest = () => detailBox;
assert.equal(observationCalls,0);
observationRequest = async () => {throw new Error('暂时无法读取观测');};
detailRoot.querySelector = () => detailBox;
await click('cell', '0:sop_plan');
await tick();
assert.match(observationPanel.innerHTML,/暂时无法读取观测.*重新读取/);
observationRequest = async () => ({observations:[
  {as_of:'2026-11-16',quantity:915,report_name:'周一快照',date_basis:'system',observed_at:'2026-11-18T08:00:00'},
  {as_of:'2026-11-16',quantity:915,report_name:'月中快照',date_basis:'system',observed_at:'2026-11-18T09:00:00'},
]});
detailRoot.listeners.click({target:{closest:()=>({dataset:{rec:'retry-observations'},closest:()=>detailBox})}});
await tick();
assert.equal(observationPanel.innerHTML.match(/<li>915/g).length,1);
assert.doesNotMatch(observationPanel.innerHTML,/<strong>快照观测/);
assert.match(observationPanel.innerHTML,/同日数值不同，待核对/);
assert.match(observationPanel.innerHTML,/正式计划变更日 2026-11-16 · 周一快照 · 快照观测日 2026-11-18/);
await click('cell', '0:sop_plan');
await tick();
assert.equal(observationCalls,2, 'Loaded observations are not requested again for the same panel.');
const waiting = Promise.withResolvers();
observationRequest = () => waiting.promise;
delete detailBox.dataset.observationState;
await click('cell', '0:sop_plan');
await page.load();
waiting.resolve({observations:[{as_of:'2026-11-15',quantity:95,report_name:'过期请求',date_basis:'snapshot'}]});
await tick();
assert.doesNotMatch(observationPanel.innerHTML,/过期请求/);
detailRoot.querySelector = () => null;
delete globalThis.document;
await click('result-filter','locks');
assert.match(markup, />较两个月前一级计委<span class="rec-tag">计算</);
await change('result-month','2027-01');
assert.match(markup, /2027-01-31 24:00/);
assert.doesNotMatch(markup, /2026-11-30 24:00|>912</);
await change('result-target','other');
await click('mode','progress');
await click('mode','batch');
assert.match(markup, /<option value="2027-01" selected>/);
assert.match(markup, /<option value="other" selected>/);
assert.match(markup, />214</);
assert.doesNotMatch(markup, />413</);
await click('result-filter','stock');
assert.match(markup, /当前筛选下暂无对账数据/);
await change('result-target','');
assert.match(markup, /月末库存/);
assert.match(markup, />415</);
assert.doesNotMatch(markup, /计算期末库存|库存差额|>328</);
assert.doesNotMatch(markup, /较两个月前一级计委/);
await change('result-month','');
assert.match(markup, />328</);
await change('result-month','2027-01');
await change('report','weekly/2026-11-16');
assert.match(markup, /data-rec="mode" data-id="progress"/);
await click('mode','progress');
assert.doesNotMatch(markup, /周报存档|计算期末库存/);
await click('mode','batch');
assert.match(markup, /<option value="weekly\/2026-11-16" selected>/);
assert.match(markup, /<option value="" selected>全部月份<\/option>/);
assert.match(markup, /计算期末库存/);
assert.match(markup, />80</);
assert.doesNotMatch(markup, /统计截止/);
assert.doesNotMatch(markup, /官方销量预测偏差|代表要货与SOP差额|计划量改动|取数日期|data-observe-metric/);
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
      ruleRow(key,rule.label,rule.basis ? '历史周报' : rule.terms.map((term,i)=>
        (i === 0 ? '' : term[0] + ' ') + detail.metrics[term.slice(1)]).join(' ')));
    return [];
  },
};
const errorField = {textContent:''};
form.querySelector = selector => selector === '.field-error' ? errorField : null;
const openEvidence = [];
globalThis.document = {getElementById:() => form, querySelectorAll:selector =>
  selector === '[data-rec-issue-record]' ? [...dialog.matchAll(/data-rec-issue-record="([^"]+)"/g)].map(match => ({
    dataset:{recIssueRecord:match[1]}, addEventListener(type, handler){openEvidence.push(handler);},
  })) : []};
let batchName = '';
let thresholdInputs = {large_units:'500',min_units:'100',min_percent:'10'};
globalThis.FormData = class extends Map {constructor(){super([['owner','测试员'],['name',batchName],...Object.entries(thresholdInputs)]);}};
const submit = async () => submits.submit({preventDefault(){}});
await click('issue','stock-issue');
assert.equal(openEvidence.length, 2);
openEvidence[1]();
assert.match(dialog, /name="period"[^>]*value="2027-02"[^>]*disabled/);
await click('metrics');
assert.ok(dialog.indexOf('id="rec-formulas"') < dialog.indexOf('id="rec-base"'));
assert.match(dialog, /<legend>业务预警阈值<\/legend>/);
assert.match(dialog, /绝对差 ≥ 500 辆，或绝对差 ≥ 100 辆且偏差率 ≥ 10%。基准为 0 时，绝对差 ≥ 100 辆/);
assert.match(dialog, /<legend>计算指标[^<]*(?:<[^>]+>)*5/);
for (const rule of Object.values(detail.formulas)) assert.ok(dialog.includes('value="' + rule.label + '"'));
assert.match(dialog, /月前周报的要货计划 - 交车锁单量" readonly/);
assert.match(dialog, /<textarea data-expr readonly[^>]*>本次SOP计划量 − 两个月前一级计委结论计划量/);
assert.match(dialog, /本次SOP计划量 − 本月最近一次计委结论计划量<\/textarea>/);
for (const [key, value, error] of [['min_units','0','正整数'],['large_units','12.5','正整数'],
  ['min_percent','101','100%'],['large_units','99','大于或等于']]) {
  const before = thresholdInputs[key];
  thresholdInputs[key] = value;
  await submit();
  assert.ok(errorField.textContent.includes(error));
  assert.equal(savedRules,undefined);
  thresholdInputs[key] = before;
}
thresholdInputs = {large_units:'750',min_units:'150',min_percent:'12'};
await submit();
assert.deepEqual(savedRules.formulas, detail.formulas);
assert.deepEqual(savedRules.alert_thresholds, {large_units:750,min_units:150,min_percent:12});
await click('metrics');
assert.match(dialog,/绝对差 ≥ 750 辆，或绝对差 ≥ 150 辆且偏差率 ≥ 12%/);

const alerts = [
  {id:'plan-alert',type:'plan_change_large',title:'计划量改动过大',record_ids:[]},
  {id:'demand-alert',type:'demand_plan_deviation',title:'要货计划偏差过大',record_ids:['unmatched-stock']},
  {id:'forecast-alert',type:'forecast_bias_large',title:'月结预测偏差过大',record_ids:[]},
  {id:'supply-alert',type:'supply_actual_shortfall',title:'供应兑现缺口过大',record_ids:['record-0']},
].map(item=>({...item,group_key:'model-nov',detail:'偏差 750 辆，基准 1000 辆。'}));
detail.result.issues.push(...alerts);
await click('show-issues');
assert.ok(markup.indexOf('data-id="plan-alert"') < markup.indexOf('data-id="plan-issue"'));
assert.ok(markup.indexOf('data-id="plan-alert"') < markup.indexOf('data-id="stock-issue"'));
await click('result-filter','locks');
assert.match(markup,/计划量改动过大/);
assert.match(markup,/要货计划偏差过大/);
assert.match(markup,/月结预测偏差过大/);
assert.doesNotMatch(markup,/供应兑现缺口过大/);
await click('issue','plan-alert');
assert.match(dialog,/智界 R7 2027款 · 2026-11 · 全部仓库/);
assert.match(dialog,/偏差 750 辆，基准 1000 辆/);
assert.doesNotMatch(dialog,/data-rec-issue-record/);
await click('result-filter','supply');
assert.match(markup,/供应兑现缺口过大/);
assert.doesNotMatch(markup,/计划量改动过大|要货计划偏差过大|月结预测偏差过大/);
await click('result-filter','stock');
assert.doesNotMatch(markup,/计划量改动过大|要货计划偏差过大|月结预测偏差过大|供应兑现缺口过大/);
await change('report','weekly/2026-11-16');
assert.doesNotMatch(markup,/计划量改动过大|要货计划偏差过大|月结预测偏差过大|供应兑现缺口过大/);
detail.result.issues.splice(-alerts.length);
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
assert.match(dialog, /3 项异常/);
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
assert.equal(controls.get('save-batch').disabled,false);
await click('save-batch');
assert.match(dialog, /保存当前对账批次/);
assert.match(dialog, /name="name"[^>]*value="2026-12-02 资料对账"/);
assert.match(dialog, /资料来源<strong>当前资料/);
assert.doesNotMatch(dialog, /开始月份|结束月份|type="month"/);
batchName = '   ';
await submit();
assert.equal(saveRequests.length,0);
assert.match(errorField.textContent, /请填写批次名称/);
batchName = '  月中复核  ';
await submit();
assert.match(errorField.textContent,/响应中断/);
await submit();
assert.equal(saveRequests.length,2);
assert.ok(saveRequests[0].request_id);
assert.equal(saveRequests[0].name, '月中复核');
assert.equal(saveRequests[0].owner, '测试员');
assert.match(markup, /<optgroup label="手动对账"><option value="manual\/example" selected>月中复核/);
assert.equal(controls.get('metrics').disabled,true);
earlierSaves = [{id:'same-second',name:storedName,created_at:'2026-12-02 09:01:05'},
  {id:'earlier',name:storedName,created_at:'2026-12-02 09:00:00'}];
await change('report','workspace');
await change('report','manual/example');
assert.match(markup, /value="manual\/example" selected>月中复核 · 2026-12-02 09:01:05（2）</);
assert.match(markup, /value="manual\/same-second">月中复核 · 2026-12-02 09:01:05</);
assert.match(markup, /value="manual\/earlier">月中复核 · 2026-12-02 09:00:00</);
writes = false;
await page.load();
assert.equal(controls.get('save-batch').disabled,true);
await click('save-batch');
assert.equal(dialog,'');
console.log('PASS: reconciliation navigation, filters, forecast formulas, monthly finalization and saving current batches from history.');
