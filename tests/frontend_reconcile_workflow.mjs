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
const detail = {id:'workspace', name:'当前资料', months:['2026-11','2027-01'], baseline_at:'2026-12-02 08:15:30',
  sources:[{id:'source', type:'excel', name:'资料.xlsx', owner:'测试', created_at:'2026-11-17'}],
  targets:[{id:'model', brand:'智界', label:'智界 R7 2027款'},{id:'other', brand:'享界', label:'另一车型'},
    {id:'orphan-model', brand:'智界',label:'待核车型'}],
  metrics:{sop_plan:'SOP计划量', monthly_stock:'月末库存', demand_plan:'要货计划', rep_forecast:'计划代表预测销量', locked_orders:'交车锁单量', supply_plan:'供应计划'},
  formulas:{
    plan_change:{label:'计划量改动',terms:['+sop_plan'],basis:'committee_plans'},
    supply_gap:{label:'供应缺口',terms:['+sop_plan','-supply_plan']},
    official_forecast_bias:{label:'官方销量预测偏差',terms:['+demand_plan','-locked_orders'],basis:'pre_month_weekly'},
    rep_forecast_bias:{label:'代表销量预测偏差',terms:['+rep_forecast','-locked_orders'],basis:'pre_month_weekly'},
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
     calculated:{official_forecast_bias:0, rep_forecast_bias:-12},
     forecast_basis:{rep_forecast_bias:{week_of:'2026-10-26',forecast:300}}},
    {target_id:'model', period:'2027-01', values:{sop_plan:413, monthly_stock:415}},
    {target_id:'other', period:'2027-01', values:{sop_plan:214}},
  ], issues:[{id:'plan-issue',group_key:'model-nov',title:'计划值冲突',detail:'两份计划不一致',record_ids:['record-0']},
    {id:'stock-issue',group_key:null,title:'库存缺项',detail:'原始库存记录缺少库区',record_ids:['unmatched-stock']},
    {id:'unknown-issue',group_key:null,title:'未识别记录',detail:'原始期间未知',record_ids:[]}]},
};
detail.result.groups[0].plan_difficulty = {
  id:'model', label:'智界 R7 2027款', plan:3000, locked:1800, cutoff:'2026-11-20', lag_days:3, gap:1200,
  remaining_days:10, required_daily:120, attainment:0.6, avg7:90, avg28:95, projection:[2700,2750],
  history:{samples:0, archived_samples:0, plan_samples:0, probability:null, reason:'样本不足', holdout:{brier:null},
    methods:Object.fromEntries(['recent_7','recent_28','weekday','month_progress'].map(key=>[key,{plan_checks:{}}]))},
};
const archived = {...detail, months:['2026-11'], period_cutoffs:undefined, baseline_at:undefined,
  targets:[{id:'model', label:'智界 R7 2027款'}],
  metrics:{closing_stock:'期末库存'}, formulas:{expected_closing:{label:'计算期末库存',terms:['+closing_stock']}},
  result:{groups:[{target_id:'model',period:'2026-11',values:{closing_stock:81},balance:{expected_closing:80,difference:1}}],issues:[]}};
const monthlyUrl = '/api/reconcile/monthly/2026-11';
let month = {...detail,id:'2026-11',month_of:'2026-11',status:'pending',revision:5,review_token:'draft-A',created_at:'2026-12-01'};
let writes = true, dialog = '', savedRules, finalizeRequests = [], notices = [], submits = {};
let emptyWorkspace = true, manualSnapshot, storedName, saveRequests = [], earlierSaves = [];
let observationRequest, observationCalls = 0, batchUnavailable = false;
const page = createReconcilePage({host, api:async (url, body) => {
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
  return {rounds:[], weekly_results:[{week_of:'2026-11-20'},{week_of:'2026-11-16'}], monthly_results:[{month:month.month_of,status:month.status}],
    manual_results:manualSnapshot ? [{id:'example',name:storedName,created_at:'2026-12-02 09:01:05'},...earlierSaves] : [],
    current_month:'2026-12',current_date:'2026-12-02'};
}, serviceFetch:async()=>{throw new Error('Unexpected download');},
  openDialog(html){dialog=html;submits={};}, closeDialog(){dialog='';}, toast(message){notices.push(message);},
  esc:value=>String(value??''), fmt:value=>String(value??'—'), dateText:value=>value, isActive:()=>true,
  getOwner:()=>'测试员',canWrite:()=>writes,rememberOwner(){}});
const click = async (rec, id='') => listeners.click({target:{closest:()=>({dataset:{rec,id}})}});
const change = async (recChange, value) => listeners.change({target:{dataset:{recChange},value,checked:value === true}});
batchUnavailable = true;
await page.load();
assert.match(markup, /批次读取失败/);
batchUnavailable = false;
await click('retry');
assert.match(markup, /当前筛选下暂无对账数据/);
assert.equal(controls.get('save-batch').disabled,false);
assert.doesNotMatch(markup, /rec-more|rec-menu|>更多</);
assert.match(markup, /class="rec-actions">.*>资料导入<.*>指标维护<.*>导出 Excel<.*>例会摘要<.*>保存当前对账批次</);
assert.ok(markup.indexOf('id="rec-tab-sources"') < markup.indexOf('id="rec-tab-records"') &&
  markup.indexOf('id="rec-tab-records"') < markup.indexOf('id="rec-tab-results"'), 'Tabs follow the import, confirm, result order.');
assert.match(markup, /<span class="badge blue">实时资料<\/span><span>覆盖 2026-11 至 2027-01<\/span>/);
assert.match(markup, /id="rec-tab-results"[^>]*aria-selected="true"/);
assert.match(markup, /data-id="change" aria-pressed="true"/);
const resultPanel = markup.slice(markup.indexOf('id="rec-panel"'));
assert.equal((resultPanel.match(/data-rec="result-filter"/g) || []).length, 4);
assert.match(resultPanel, /计划量改动.*计划量达成.*销量预测偏差.*计划与供应.*仅看异常.*显示空指标.*当前筛选下暂无对账数据/);
assert.doesNotMatch(resultPanel, /data-rec-change="(?:report|brand|result-month|result-target)"|>库存<|计划与锁单/);
assert.match(markup, /品牌<select data-rec-change="brand">.*全部品牌/);
assert.doesNotMatch(markup, /全部指标|月末锁单|data-rec="mode"/);
assert.equal((markup.match(/class="rec-step"/g) || []).length, 3);
await click('view','sources');
assert.match(markup, /暂无导入资料/);
assert.doesNotMatch(markup, /data-rec="result-filter"|rec-filter-checks/);
assert.equal((markup.match(/data-rec="import"/g) || []).length,1);
emptyWorkspace = false;
await page.load({showResults:true});
assert.doesNotMatch(markup, /class="rec-stats"|最近资料日期|对账车型/);
assert.doesNotMatch(markup, /data-rec-change="month"/);
assert.match(markup, /<optgroup label="周度对账">.*2026-11-20 周报.*2026-11-16 周报/);
assert.match(markup, /data-rec="export"/,'Export is available before entering results.');
assert.doesNotMatch(markup, /rec-tab-issues|异常核对/);
detail.targets.push({id:'trim', brand:'智界', label:'智界 R7 2027款 · Pro', level:'version'});
detail.result.groups.push({...detail.result.groups[0], target_id:'trim', key:'trim-nov'});
detail.result.issues.push({id:'trim-alert', type:'plan_change_large', group_key:'trim-nov', title:'版本计划量改动较大', record_ids:[]});
await page.load();
assert.match(markup, /<option value="" selected>全部车型<\/option>/);
assert.doesNotMatch(markup, / · Pro|版本计划量改动较大|value="trim"/);
await change('only-issues', true);
assert.match(markup, /计划值冲突/);
assert.doesNotMatch(markup, / · Pro|版本计划量改动较大/);
await change('only-issues', false);
const later = {...detail.result.groups[0], target_id:'other', key:'other-nov'};
detail.result.groups.unshift(later);
detail.result.issues.push({id:'other-alert',type:'plan_change_large',group_key:'other-nov',title:'车型改动预警',record_ids:[]});
for (const id of ['difficulty','forecast','supply','change']) {
  await click('result-filter',id);
  await change('result-target','trim');
  assert.match(markup, /<option value="" selected>全部车型<\/option>/);
  assert.doesNotMatch(markup, / · Pro|版本计划量改动较大|value="trim"/);
  const rowLabels = () => [...markup.matchAll(/scope="rowgroup"[^>]*class="rec-col-model">([^<]+)/g)].map(m => m[1]);
  assert.deepEqual(rowLabels(), ['智界 R7 2027款','另一车型'], id);
  if (id === 'change') {
    await change('only-issues',true);
    assert.deepEqual(rowLabels(), ['智界 R7 2027款','另一车型'], 'Risk priority must not reorder models.');
    await change('only-issues',false);
  }
}
detail.result.groups.shift();
detail.result.issues.pop();
detail.targets.pop();
detail.result.groups.pop();
detail.result.issues.pop();
await change('result-target','model');
await change('brand','享界');
assert.match(markup, /value="享界" selected/);
assert.doesNotMatch(markup, /智界 R7|待核车型|>912<|计划值冲突/);
assert.match(markup, />214</);
await click('view','sources');
assert.doesNotMatch(markup, /资料.xlsx/);
await click('view','records');
assert.equal(checks.length,0);
assert.match(markup, /data-rec="show-issues" data-id="supply"/);
await click('show-issues','supply');
assert.match(markup, /库存缺项/);
assert.doesNotMatch(markup, /未识别记录|计划值冲突|待核车型/);
await click('view','records');
await change('brand','智界');
assert.equal(checks.length,100);
await click('select-page');
await change('brand','享界');
assert.equal(controls.get('count').textContent,'已选 0');
await change('brand','');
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
await click('select-page');
detail.records.forEach(record => { record.status = 'confirmed'; });
await page.load();
assert.equal(controls.get('count').textContent,'已选 0');
assert.equal(controls.get('exclude-selected').disabled,true);
assert.match(markup, /data-rec="show-issues"[^>]*>查看异常结果/);
await click('show-issues');
assert.match(markup, /data-rec-change="only-issues" checked/);
assert.match(markup, /计划值冲突/);
assert.doesNotMatch(markup, /库存缺项/);
assert.match(markup, /未识别记录/);
assert.doesNotMatch(markup, />413<|>214</);
await change('result-month','2026-12');
await change('result-target','orphan-model');
await click('result-filter','supply');
assert.match(markup, /库存缺项/);
assert.doesNotMatch(markup, /计划值冲突|未识别记录/);
await change('brand','享界');
assert.doesNotMatch(markup, /库存缺项|待核车型/);
await change('brand','');
await change('result-month','2027-02');
await change('result-target','other');
assert.match(markup, /库存缺项/, 'Both records sharing an evidence ID can be found through their own month and vehicle.');
await change('result-month','');
await change('result-target','orphan-model');
const corrected = detail.baseline_records.shift();
await page.load();
assert.match(markup, /<option value="" selected>全部车型<\/option>/, 'Refreshing after the selected vehicle loses its last row clears the stale filter.');
assert.match(markup, /库存缺项/);
detail.baseline_records.unshift(corrected);
await page.load();
await change('result-month','2026-12');
await change('result-target','orphan-model');
await click('result-filter','change');
assert.match(markup, /当前筛选下暂无异常/);
await change('result-target','model');
await change('result-month','2026-11');
assert.match(markup, /计划值冲突/);
await click('result-filter','forecast');
assert.doesNotMatch(markup, /计划值冲突/);
await page.load({showResults:true});
assert.doesNotMatch(markup, /data-rec-change="only-issues" checked/);
assert.doesNotMatch(markup, /:plan_difficulty|官方销量预测偏差/);
await click('result-filter','difficulty');
assert.doesNotMatch(markup, /较两个月前一级计委|官方销量预测偏差/);
assert.match(markup, />计划量达成<\/th>/);
assert.doesNotMatch(markup, /2027-01|2027-02|计划量达成难度/);
assert.match(markup, /需 120 台.天 · 较近 7 天需提速 33.3% · 滞后 3 天/);
assert.match(markup, /SOP 计划量 3000 台/);
const progressCells = () => Object.fromEntries(
  [...markup.matchAll(/rec-progress-value"[^>]*data-id="0:([^"]+)"[^>]*>(.*?)<\/button>/g)]
    .map(([,key,html]) => [key, html.replace(/<[^>]*>/g, '')]));
assert.deepEqual(progressCells(), {
  locked:'完整至 2026-11-20 1,800 台', attainment:'60.0%', gap:'还差 1,200 台', remaining_days:'10 天',
  required_daily:'120 台/天', avg7:'90 台/天', avg28:'95 台/天', projection:'2,700 – 2,750 台',
});
assert.doesNotMatch(markup, /rec-progress-value"[^>]*data-id="[12]:/, 'Future months have no daily progress.');
await click('cell','0:required_daily');
assert.match(dialog, /完整至 2026-11-20.*还差 1,200.*历史验证/);
assert.match(dialog, /近 7 天日均.*2026-11-14 至 2026-11-20.*近 28 天日均.*2026-10-24 至 2026-11-20/);
await click('cell','0:plan_difficulty');
for (const text of ['完整至 2026-11-20','还差 1,200','60.0%','2,700 – 2,750','样本不足']) assert.ok(dialog.includes(text));
assert.doesNotMatch(dialog, /达标概率|NaN|Infinity/);
assert.match(dialog, /计划量达成/);
await click('result-filter','forecast');
assert.doesNotMatch(markup, /:plan_difficulty|rec-progress-value|较两个月前一级计委|代表要货与SOP差额/);
assert.match(markup, /title="官方销量预测偏差 = 月前周报的要货计划 − 交车锁单量">官方销量预测偏差<\/th>/);
assert.match(markup, /销量预测偏差 = 月前周报预测 − 月结锁单量/);
assert.doesNotMatch(markup, /2027-01|2027-02/);
assert.match(markup, />代表销量预测偏差<\/th>/);
await click('result-filter','difficulty');
const difficulty = detail.result.groups[0].plan_difficulty;
detail.result.groups[0].plan_difficulty = {...difficulty,plan:0,gap:-1800,required_daily:0,attainment:null,history:null};
await page.load();
assert.match(markup, /计划为 0/);
assert.equal(progressCells().attainment, undefined);
assert.equal(progressCells().required_daily, '0 台/天');
await click('cell','0:plan_difficulty');
assert.match(dialog, /达成率<.span><strong>—/);
detail.result.groups[0].plan_difficulty = {...difficulty, cutoff:'2026-11-30', lag_days:0, remaining_days:0,
  required_daily:null, projection:[], history:null};
await page.load();
assert.equal(progressCells().gap, '最终差 1,200 台');
assert.equal(progressCells().remaining_days, '0 天');
assert.equal(progressCells().required_daily, undefined);
assert.equal(progressCells().projection, undefined);
detail.result.groups[0].plan_difficulty = {...difficulty, cutoff:null, latest:'2026-11-20', locked:null,
  attainment:null, gap:null, required_daily:null, avg7:0, avg28:null, projection:[], reason:'缺少月初日量', history:null};
await page.load();
assert.deepEqual(progressCells(), {locked:'最新日量 2026-11-20 —', remaining_days:'10 天', avg7:'0 台/天'});
assert.match(markup, /缺少月初日量/);
await change('result-month','2027-01');
assert.doesNotMatch(markup, /2027-01/);
assert.match(markup, /最新日量 2026-11-20/);
await change('result-month','');
detail.result.groups[0].plan_difficulty = difficulty;
await click('result-filter','supply');
assert.doesNotMatch(markup, /:plan_difficulty|较上月一级计委|官方销量预测偏差/);
assert.match(markup, /title="供应缺口 = SOP计划量 − 供应计划">供应缺口<\/th>/);
await click('result-filter','forecast');
assert.match(markup, /data-id="0:rep_forecast_bias"[^>]*title="预测基准 2026-10-26 周报">-12</);
assert.match(markup, /data-id="0:rep_forecast"[^>]*>300</);
assert.match(markup, /data-id="0:official_forecast_bias"[^>]*>0</);
await click('result-filter','change');
assert.match(markup, /<option value="" selected>全部月份<\/option>/);
assert.match(markup, /<th scope="col" class="rec-col-period">2026-11<small>业务月末 2026-11-30 24:00<\/small><\/th><th scope="col" class="rec-col-period">2027-01/,
  'Months are columns, in order, with their cutoffs.');
assert.match(markup, /<th scope="rowgroup" rowspan="\d+" class="rec-col-model">智界 R7 2027款<\/th>/);
assert.match(markup, />较两个月前一级计委<\/th>/);
assert.match(markup, />较上月一级计委<\/th>/);
assert.match(markup, />较本月最近一次计委<\/th>/, 'Calculated metrics stay visible even before they have values.');
assert.doesNotMatch(markup, />供应计划<\/th>/, 'Empty base metrics stay hidden by default.');
assert.match(markup, /class="rec-number rec-delta-up"><button[^>]*data-id="0:sop_plan"[^>]*>\+12</);
assert.match(markup, /class="rec-number rec-delta-flat"><button[^>]*data-id="0:sop_plan"[^>]*>0</);
assert.match(markup, /<td class="rec-void"><\/td>/, 'A model without data for a month leaves an inert cell.');
assert.doesNotMatch(markup.slice(markup.indexOf('<table class="rec-matrix">')), /<summary>|data-observe-metric/, 'Detail moved out of the table cells.');
const detailRoot = {listeners:{}, addEventListener(type, handler) { this.listeners[type] = handler; }, querySelector:() => null};
globalThis.document = {querySelector:selector => selector === '.rec-detail' ? detailRoot : null};
await click('cell', '0:sop_plan');
assert.match(dialog, /<h2>智界 R7 2027款<\/h2><div class="rec-count">2026-11 · 全部仓库<br>本次取数 2026-12-02 08:15:30（北京时间）<\/div>/);
assert.match(markup, /2026-09、2026-10 各取最后一次适用的一级计委，2026-11 取当时最近一次/);
assert.match(markup, /title="计委决议日 2026-10-23"/);
assert.match(dialog, /两个月前一级计委<small>会议日 2026-09-18 · 一级计委<\/small><\/span><strong class="rec-delta-up">\+12<\/strong><small>本次 912 − 结论 900/);
assert.match(dialog, /上月一级计委<small>会议日 2026-10-23 · 一级计委<\/small><\/span><strong class="rec-delta-flat">0</);
assert.match(dialog, /本月最近一次计委<small>会议日 2026-11-13 · 三级计委<\/small><\/span><strong class="rec-delta-flat">—</);
assert.match(dialog, /<h3>资料日期与版本<\/h3>.*2026-11-16 · 912.*本次采用/);
assert.equal(dialog.split('2026-11-16').length - 1, 1);
assert.match(dialog, /data-observe-metric="sop_plan" data-observe-group="model-nov"/);
assert.match(dialog, /data-rec-cell-issue="plan-issue"[^>]*>计划值冲突/);
await click('result-filter','supply');
await click('cell', '0:monthly_stock');
assert.match(dialog, /2026-11-08 · 0/);
assert.match(dialog, /日期未注明 · —/);
assert.match(dialog, /资料.xlsx · 库存A2 · 53/);
assert.match(dialog, /SOP 基准 · 原基准 · 54/);
assert.doesNotMatch(dialog, /data-observe-metric/);
await click('result-filter','difficulty');
assert.doesNotMatch(markup, /data-id="0:locked_orders"/);
await change('show-empty', true);
assert.match(markup, /data-id="0:locked_orders"/);
await click('result-filter','supply');
assert.match(markup, />供应计划<\/th>/);
await click('result-filter','difficulty');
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
assert.match(observationPanel.innerHTML,/计划变更日 2026-11-16 · 周一快照 · 快照观测日 2026-11-18/);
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
await click('result-filter','change');
assert.match(markup, />较两个月前一级计委<\/th>/);
await change('result-month','2027-01');
assert.match(markup, /2027-01-31 24:00/);
assert.doesNotMatch(markup, /2026-11-30 24:00|>912</);
await change('result-target','other');
assert.match(markup, /<option value="2027-01" selected>/);
assert.match(markup, /<option value="other" selected>/);
assert.match(markup, />214</);
assert.doesNotMatch(markup, />413</);
await click('result-filter','forecast');
assert.doesNotMatch(markup, /2027-01|2027-02|>214</);
assert.match(markup, /代表销量预测偏差/);
await click('result-filter','supply');
await change('result-month','2027-01');
await change('result-target','');
assert.match(markup, /月末库存/);
assert.match(markup, />415</);
assert.doesNotMatch(markup, /计算期末库存|库存差额|>328</);
assert.doesNotMatch(markup, /较两个月前一级计委/);
await change('result-month','');
assert.match(markup, />328</);
await change('result-month','2027-01');
await change('report','weekly/2026-11-16');
assert.doesNotMatch(markup, /需 120 台/);
await click('result-filter','supply');
await change('brand','智界');
assert.match(markup, /value="智界" selected/);
await change('brand','');
assert.match(markup, /<option value="weekly\/2026-11-16" selected>/);
assert.match(markup, /<option value="" selected>全部月份<\/option>/);
assert.match(markup, /计算期末库存/);
assert.match(markup, /取数时间未留存/);
assert.match(markup, />80</);
assert.doesNotMatch(markup, /统计截止/);
assert.doesNotMatch(markup, /官方销量预测偏差|代表要货与SOP差额|较上月一级计委|取数日期|data-observe-metric/);
await change('report','monthly/2026-11');
assert.match(markup, /<optgroup label="月末对账">/);
assert.match(markup, /生成于 2026-12-01.*草案取数 2026-12-02 08:15:30/);
assert.equal(controls.get('metrics').disabled, true);
assert.equal(controls.get('finalize').disabled, false);
await click('supplement');
assert.match(markup, /<option value="workspace" selected>/);
assert.equal(controls.get('import').disabled, false);

let renameLabels={};
const ruleRow = (key,label,expression) => ({dataset:{rule:key},querySelector:selector => ({
  value:selector === '[data-label]' ? label : expression,
})});
const form = {
  addEventListener(type,handler){submits[type]=handler;},closest(){return null;},querySelector(){return null;},
  querySelectorAll(selector){
    if (selector.startsWith('#rec-base')) return Object.entries(detail.metrics).map(([key,label])=>ruleRow(key,renameLabels[key]??label));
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
let thresholdInputs = {min_percent:'10'};
globalThis.FormData = class extends Map {constructor(){super([['owner','测试员'],['name',batchName],...Object.entries(thresholdInputs)]);}};
const submit = async () => submits.submit({preventDefault(){}});
await click('issue','stock-issue');
assert.equal(openEvidence.length, 2);
openEvidence[1]();
assert.match(dialog, /name="period"[^>]*value="2027-02"[^>]*disabled/);
await click('metrics');
assert.ok(dialog.indexOf('id="rec-formulas"') < dialog.indexOf('id="rec-base"'));
assert.match(dialog, /<legend>业务预警阈值<\/legend>/);
assert.match(dialog, /name="min_percent".*value="10".*零基准有差异.*供应缺口大于 0 台/);
assert.doesNotMatch(dialog, /min_units|large_units|大额差值|最小差值/);
assert.match(dialog, /<legend>计算指标[^<]*(?:<[^>]+>)*5/);
assert.match(dialog, /value="计划量达成" readonly.*剩余日均所需.*取数时的 SOP 计划量/);
assert.doesNotMatch(dialog, /代表要货与SOP差额/);
for (const rule of Object.values(detail.formulas)) assert.ok(dialog.includes('value="' + rule.label + '"'));
assert.match(dialog, /月前周报的要货计划 - 交车锁单量" readonly/);
assert.match(dialog, /<textarea data-expr readonly[^>]*>本次SOP计划量 − 两个月前一级计委结论计划量/);
assert.match(dialog, /本次SOP计划量 − 本月最近一次计委结论计划量<\/textarea>/);
for (const [key, value, error] of [['min_percent','0','正整数'],['min_percent','12.5','正整数'],
  ['min_percent','101','100%']]) {
  const before = thresholdInputs[key];
  thresholdInputs[key] = value;
  await submit();
  assert.ok(errorField.textContent.includes(error));
  assert.equal(savedRules,undefined);
  thresholdInputs[key] = before;
}
thresholdInputs = {min_percent:'12'};
await submit();
assert.deepEqual(savedRules.formulas, detail.formulas);
assert.deepEqual(savedRules.alert_thresholds, {min_percent:12});
await click('metrics');
renameLabels={sop_plan:'供应计划',supply_plan:'供应量'};
await submit();
assert.equal(savedRules.metrics.sop_plan,'供应计划');
assert.deepEqual(savedRules.formulas.supply_gap.terms,['+sop_plan','-supply_plan']);
renameLabels={};
await click('metrics');
assert.match(dialog,/name="min_percent".*value="12"/);

const alerts = [
  {id:'risk',type:'attainment_risk',category:'risk',view:'difficulty',title:'本月计划达成风险',record_ids:[]},
  {id:'lag',type:'lock_lag',category:'missing',view:'difficulty',title:'锁单更新滞后',record_ids:[]},
  {id:'zero',type:'zero_baseline',category:'quality',view:'difficulty',title:'零基准有差异',record_ids:[]},
  {id:'plan-alert',type:'plan_change_large',title:'计划量改动过大',record_ids:[]},
  {id:'demand-alert',type:'demand_plan_deviation',title:'要货计划偏差过大',record_ids:['unmatched-stock']},
  {id:'forecast-alert',type:'forecast_bias_large',title:'月结预测偏差过大',record_ids:[]},
  {id:'supply-alert',type:'supply_actual_shortfall',title:'供应兑现缺口过大',record_ids:['record-0']},
  {id:'missing-supply',type:'missing_data',title:'缺少供应计划',category:'missing',view:'supply',missing_metrics:['supply_plan'],record_ids:[]},
].map(item=>({...item,group_key:'model-nov',detail:'偏差 750 辆，基准 1000 辆。'}));
detail.result.issues.push(...alerts);
await click('show-issues');
assert.ok(markup.indexOf('data-id="plan-alert"') < markup.indexOf('data-id="plan-issue"'));
assert.doesNotMatch(markup, /库存缺项/);
assert.match(markup,/计划量改动过大/);
assert.doesNotMatch(markup,/要货计划偏差过大|月结预测偏差过大/);
await click('result-filter','forecast');
assert.doesNotMatch(markup,/计划量改动过大/);
assert.match(markup,/要货计划偏差过大/);
assert.match(markup,/月结预测偏差过大/);
assert.doesNotMatch(markup,/供应兑现缺口过大/);
await click('result-filter','change');
await click('issue','plan-alert');
assert.match(dialog,/智界 R7 2027款 · 2026-11 · 全部仓库/);
assert.match(dialog,/偏差 750 辆，基准 1000 辆/);
assert.doesNotMatch(dialog,/data-rec-issue-record/);
await click('result-filter','supply');
assert.match(markup,/供应兑现缺口过大/);
assert.doesNotMatch(markup,/计划量改动过大|要货计划偏差过大|月结预测偏差过大/);
await change('issue-category', 'missing');
assert.match(markup,/缺少供应计划.*>供应计划<\/th>/);
assert.doesNotMatch(markup,/供应兑现缺口过大/);
await change('issue-category', '');
await click('result-filter','difficulty');
assert.doesNotMatch(markup,/缺少供应计划/);
assert.doesNotMatch(markup,/计划量改动过大|要货计划偏差过大|月结预测偏差过大|供应兑现缺口过大/);
assert.match(markup, /全部异常.*业务风险.*待补数据.*数据质量.*本月计划达成风险.*锁单更新滞后.*零基准有差异/);
await change('issue-category', 'missing');
assert.match(markup, /锁单更新滞后/);
assert.doesNotMatch(markup, /本月计划达成风险|零基准有差异/);
await change('issue-category', 'risk');
assert.match(markup, /本月计划达成风险/);
assert.doesNotMatch(markup, /锁单更新滞后|零基准有差异/);
await change('issue-category', 'quality');
assert.match(markup, /零基准有差异/);
assert.doesNotMatch(markup, /本月计划达成风险|锁单更新滞后/);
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
assert.match(markup, /批次取数 2026-12-02 08:15:30/);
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
// Previously archived reports retain their original month-opening basis.
for (const key of ['official_forecast_bias','rep_forecast_bias']) detail.formulas[key].basis = 'pre_month_snapshot';
const historic = detail.result.groups[0];
historic.opening = {cutoff:'2026-10-31 24:00',snapshot_id:10,values:{sop_plan:3000,demand_plan:2100,rep_forecast:2000}};
historic.plan_difficulty = {...difficulty,plan_cutoff:historic.opening.cutoff,remaining_days:0,cutoff:'2026-11-30',lag_days:0};
historic.plan_difficulty.lock_file_updated_at = '2026-12-01T18:03:27+08:00';
historic.values.demand_plan = 2222;
historic.values.rep_forecast = 3333;
historic.forecast_basis = {official_forecast_bias:{forecast:2100,locked_orders:1800},rep_forecast_bias:{forecast:2000,locked_orders:1800}};
historic.calculated = {official_forecast_bias:300,rep_forecast_bias:200};
detail.result.groups.push({...historic,key:'model-dec',period:'2026-12',calculated:{},forecast_basis:{},
  opening:{cutoff:'2026-11-30 24:00',snapshot_id:11,values:{sop_plan:0,demand_plan:0,rep_forecast:600}},
  plan_difficulty:{...difficulty,plan:0,attainment:null,gap:-1800,required_daily:0,cutoff:'2026-12-01'}},
  {...historic,key:'older',period:'2024-03',comparison_only:true,calculated:{},forecast_basis:{},
   opening:{cutoff:'2024-02-29 24:00',values:{},reason:'缺少月初快照'},plan_difficulty:null});
await change('report','workspace');
await click('result-filter','difficulty');
assert.match(markup, /2026-12<small>计划冻结 2026-11-30 24:00.*2026-11<small>计划冻结 2026-10-31 24:00.*2024-03<small>应冻结 2024-02-29 24:00/);
assert.match(markup, /上月末 24:00 冻结计划量.*缺少月初快照.*>0<.*>3000</);
assert.doesNotMatch(markup, /2027-01|>912<|SOP 计划量 3000/);
await click('cell','0:sop_plan');
assert.match(dialog,/2026-10-31 24:00.*自动快照 #10/);
await click('result-filter','forecast');
assert.match(markup, /上月末 24:00 冻结预测.*预测冻结 2026-11-30 24:00.*本月未结.*>2100<.*>2000<.*>300</);
await click('cell', '0:official_forecast_bias');
assert.match(dialog, /上月末冻结时点 2026-10-31 24:00.*锁单完整至 2026-11-30.*锁单源文件更新于 2026-12-01 18:03/);
assert.doesNotMatch(dialog, /2026-11-30 24:00/);
await click('cell', '0:locked_orders');
assert.match(dialog, /完整至 2026-11-30.*锁单源文件更新于 2026-12-01 18:03/);
assert.doesNotMatch(markup,/2027-01|>2222<|>3333<|月前周报/);
await click('result-filter','change');
assert.match(markup, /2027-01.*>912</);
assert.doesNotMatch(markup, /2024-03/);
// Shared guidance belongs to the view or column. Different dates stay with their own model.
const another = {...historic, key:'another-nov', target_id:'other', model:'另一车型'};
const december = detail.result.groups.find(group => group.key === 'model-dec');
detail.result.groups.push(another, {...december, key:'another-dec', target_id:'other', model:'另一车型'});
await page.load();
const occurrences = text => markup.replace(/<[^>]+>/g, '').split(text).length - 1;
assert.equal(occurrences('取数口径'), 1);
assert.equal(occurrences('车型 SOP 合计 − 计委结论量'), 1);
assert.match(markup, /id="rec-basis-detail" hidden><dl><dt>计算公式<\/dt><dd>[^<]*车型 SOP 合计 − 计委结论量/);
assert.match(markup, /取数时 SOP 计划页的最新值/);
assert.doesNotMatch(markup, /正式/);
assert.doesNotMatch(markup, /rec-tag|<small class="rec-basis"/);
await click('result-filter','forecast');
assert.match(markup, /<dt>要货计划、计划代表预测销量<\/dt><dd>各业务月开始前的自动快照/);
for (const note of ['上月末 24:00 冻结预测 − 月结锁单量', '本月未结', '缺少月初快照', '锁单完整至 2026-11-30']) {
  assert.equal(occurrences(note), 1, note);
}
await click('result-filter','difficulty');
assert.equal(occurrences('累计锁单 ÷ 上月末 24:00 冻结计划量'), 1);
assert.equal(occurrences('完整至 2026-11-30'), 1);
assert.equal(occurrences('滞后 3 天'), 1);
another.plan_difficulty = {...historic.plan_difficulty, cutoff:'2026-11-29'};
await page.load();
assert.doesNotMatch(markup, /锁单完整至 2026-11-(29|30)/);
assert.match(markup, /class="rec-lock-date">完整至 2026-11-30</);
assert.match(markup, /class="rec-lock-date">完整至 2026-11-29</);
for (const tab of ['change','difficulty','forecast','supply']) {
  await click('result-filter',tab);
  assert.equal(occurrences('本次取数 2026-12-02 08:15:30（北京时间）'), 1);
  assert.match(markup, /class="rec-row rec-filter rec-result-options">[\s\S]*class="rec-result-meta"[\s\S]*<\/div><div class="rec-basis-detail" id="rec-basis-detail" hidden>/);
  assert.match(markup, /data-rec="toggle-basis" aria-expanded="false"/);
}
await click('toggle-basis');
assert.match(markup, /data-rec="toggle-basis" aria-expanded="true"/);
assert.match(markup, /<div class="rec-basis-detail" id="rec-basis-detail"><dl>/);
await click('toggle-basis');
assert.match(markup, /id="rec-basis-detail" hidden>/);
historic.time_slices.supply_plan = {record_ids:['a','b','c'],slices:[
  {as_of:'2026-12-08', record_ids:['future']}, {as_of:'2026-11-21', record_ids:['a']},
  {as_of:'2026-11-19', record_ids:['b']}, {as_of:null, record_ids:['c']}]};
await page.load();
await click('cell','0:supply_gap');
assert.match(dialog, /计算依据 · 资料日期.*SOP计划量.*2026-11-16.*供应计划.*2026-11-21、2026-11-19、日期未注明/);
assert.doesNotMatch(dialog, /2026-12-08|截止 2026-11-30/);
historic.time_slices.supply_plan = {as_of:'2026-11-16'};
await page.load();
await click('cell','0:supply_gap');
assert.match(dialog, /SOP计划量、供应计划.*2026-11-16/);
assert.equal(dialog.split('2026-11-16').length - 1, 1);
historic.restored_plan = true;
historic.time_slices.sop_plan = {as_of:'2026-10-31', record_ids:['frozen'],
  slices:[{as_of:'2026-10-31', record_ids:['frozen'], quantity:historic.opening.values.sop_plan}]};
await page.load();
await click('result-filter','supply');
await click('cell','0:supply_gap');
assert.match(dialog, /SOP计划量.*冻结于 2026-10-31 24:00.*供应计划.*2026-11-16/);
await click('result-filter','change');
assert.match(markup, /入库修正月取上月末 24:00 冻结值/);
// Only attainment takes the latest formal plan. A later receipt and a missing
// forecast snapshot must not change the plan shown for this tab.
detail.result.attainment_basis = 'latest_sop';
another.plan_difficulty = {...difficulty, plan_as_of:'2026-11-07'};
historic.plan_difficulty = {...difficulty, plan:2400, plan_as_of:'2026-11-18', before_receipt:true,
  gap:600, attainment:.75, required_daily:60};
historic.time_slices.sop_plan.slices.push({as_of:'2026-11-18', quantity:2400});
const older = detail.result.groups.find(group => group.key === 'older');
older.plan_difficulty = {...difficulty, plan:2700, plan_as_of:'2024-03-10'};
await page.load();
await click('result-filter','difficulty');
assert.match(markup, /累计锁单 ÷ 取数时的 SOP 计划量/);
assert.match(markup, />2400<.*>2700</);
assert.doesNotMatch(markup, /计划冻结|应冻结|缺少月初快照|上月末 24:00 冻结计划量/);
await click('cell','0:sop_plan');
assert.match(dialog, /2400.*入库修正前最后一版 · 版本日期 2026-11-18/);
assert.match(dialog, /其他资料版本.*2026-10-31 · 3000/);
assert.doesNotMatch(dialog, /2026-11-18 · 2400/);
assert.doesNotMatch(dialog, /冻结时点|自动快照/);
await click('cell','0:plan_difficulty');
assert.match(dialog, /入库修正前最后一版.*2026-11-18.*2,400.*75.0%/);
// Committee fallback renders meeting date and decision info instead of missing snapshot cutoff.
historic.restored_plan_source = 'committee';
historic.time_slices.sop_plan = {as_of:'2026-11-20', record_ids:['committee'],
  slices:[{as_of:'2026-11-20', record_ids:['committee'], quantity:2400}]};
historic.plan_difficulty = {...difficulty, plan:2400, plan_source:'committee', plan_as_of:'2026-11-20',
  plan_decision_id:12, plan_committee_label:'一级计委', gap:600, attainment:.75, required_daily:60};
await page.load();
await click('result-filter','supply');
await click('cell','0:supply_gap');
assert.match(dialog, /SOP计划量.*2026-11-20.*供应计划.*2026-11-16/);
assert.doesNotMatch(dialog, /冻结于/);
await click('result-filter','difficulty');
await click('cell','0:sop_plan');
assert.match(dialog, /计委决策（一级计委 · 决议日 2026-11-20 · 结论 #12）/);
await click('cell','0:plan_difficulty');
assert.match(dialog, /计委决策（一级计委 · 决议日 2026-11-20 · 结论 #12）/);
delete historic.restored_plan_source;
historic.plan_difficulty = {...difficulty, plan:2400, plan_as_of:'2026-11-18', before_receipt:true,
  gap:600, attainment:.75, required_daily:60};
historic.time_slices.sop_plan = {as_of:'2026-10-31', record_ids:['frozen'],
  slices:[{as_of:'2026-10-31', record_ids:['frozen'], quantity:historic.opening.values.sop_plan},
    {as_of:'2026-11-18', quantity:2400}]};
await page.load();
await click('result-filter','forecast');
assert.match(markup, /上月末 24:00 冻结预测.*预测冻结 2026-10-31 24:00.*缺少月初快照/);
// The warning names the missing source once, without blaming either forecast.
const snapshotWarning = {id:'no-snapshot', group_key:older.key, type:'missing_data', view:'forecast',
  category:'missing', title:'缺少月初快照', detail:'未找到 2024-02-29 24:00 的自动快照。', record_ids:[]};
detail.result.issues.push(snapshotWarning);
await page.load();
assert.equal(occurrences('缺少月初快照'), 1);
assert.doesNotMatch(markup, /缺少冻结预测|未留存冻结值/);
older.opening = {cutoff:'2024-02-29 24:00', snapshot_id:4, values:{}, missing:{rep_forecast:'晚于冻结时点'}};
older.forecast_basis = {};
older.calculated = {};
snapshotWarning.title = '月初快照未记录要货计划。代表预测晚于冻结日';
snapshotWarning.detail = '计划代表预测销量的资料日期晚于 2024-02-29 24:00，未纳入偏差计算。';
await page.load();
assert.match(markup, /月初快照未记录要货计划。代表预测晚于冻结日/);
assert.match(markup, /计划代表预测销量的资料日期晚于 2024-02-29 24:00/);
assert.match(markup, />快照未记录</);
assert.match(markup, />晚于冻结时点</);
assert.doesNotMatch(markup, /缺少月初快照|缺少冻结预测|未留存冻结值/);
// Imported SOP values remain visible in the source history, not as the committee comparison operand.
historic.values.sop_plan = 1100;
historic.current_sop_plan = 912;
historic.current_sop_record_id = 'plan-page';
historic.restored_plan = false;
december.current_sop_plan = null;
december.values = {locked_orders:1800};
december.plan_change = {};
december.time_slices = {};
historic.time_slices.sop_plan = {as_of:'2026-11-20',record_ids:['import'],slices:[
  {as_of:'2026-11-20',quantity:1100,record_ids:['import']},
  {as_of:'2026-11-16',quantity:912,record_ids:['plan-page']},
]};
detail.result.issues = [
  {id:'sop-gap',group_key:december.key,view:'change',category:'missing',type:'missing_data',
    title:'缺少SOP计划量',missing_metrics:['sop_plan'],record_ids:[]},
  {id:'live-gap',group_key:historic.key,view:'forecast_live',category:'missing',type:'missing_data',
    title:'缺少要货计划、计划代表预测销量',missing_metrics:['demand_plan','rep_forecast'],record_ids:[]},
];
await page.load({showResults:true});
await change('result-target','model');
assert.match(markup, /title="资料日期 2026-11-16">912</);
assert.doesNotMatch(markup, />1100<|要货计划|计划代表预测销量|正式/);
await click('cell','0:sop_plan');
assert.match(dialog, /本次 912 − 结论 900.*2026-11-20 · 1100<\/li>.*2026-11-16 · 912.*本次采用/);
assert.doesNotMatch(dialog, /预测|正式/);
await change('only-issues',true);
assert.match(markup, /缺少SOP计划量/);
assert.doesNotMatch(markup, /live-gap|要货计划|计划代表预测销量|>912</);
await click('result-filter','forecast');
assert.match(markup, /取数时预测异常.*缺少要货计划、计划代表预测销量/);
assert.doesNotMatch(markup, /sop-gap|查看实时预测与计划偏差/);
await change('issue-category','risk');
assert.doesNotMatch(markup, /取数时预测异常|live-gap/);
await change('issue-category','missing');
await change('result-month','2026-12');
assert.doesNotMatch(markup, /取数时预测异常|live-gap/);
// Current imports, frozen forecasts and daily lock totals can all have different source evidence.
detail.result.groups = [historic];
detail.metrics.supply_actual = '实际供应量';
detail.records = ['sop_plan','demand_plan','locked_orders'].map(metric => ({metric,id:metric,target_id:'model',period:historic.period}));
historic.plan_difficulty = {...historic.plan_difficulty,lock_source:'完整日量汇总'};
historic.opening.values = {demand_plan:2100};
historic.forecast_basis.rep_forecast_bias = {forecast:null,locked_orders:1800};
historic.calculated.rep_forecast_bias = null;
const alert = fields => ({record_ids:[],group_key:historic.key,detail:'测试',...fields});
const raw = detail.records.map(r => alert({type:'source_conflict',id:r.id,title:'资料冲突-'+r.id,record_ids:[r.id]}));
detail.result.issues = [...raw,alert({id:'rep-only',view:'forecast',type:'missing_data',title:'月初快照未记录计划代表预测销量',
  missing_metrics:['rep_forecast']})];
await page.load({showResults:true});
await click('result-filter','difficulty');
assert.doesNotMatch(markup,/资料冲突|rep-only/);
await click('result-filter','forecast');
assert.doesNotMatch(markup,/资料冲突/);
await click('cell','0:official_forecast_bias');
assert.doesNotMatch(dialog,/rep-only|代表预测/);
await click('cell','0:rep_forecast_bias');
assert.match(dialog,/rep-only/);
await change('only-issues',true);
assert.match(markup,/取数时预测异常.*资料冲突-demand_plan/);
assert.doesNotMatch(markup,/资料冲突-sop_plan/);
historic.plan_difficulty = {remaining_days:0,plan:null,locked:null};
detail.result.issues = [alert({id:'both',view:'difficulty',type:'missing_data',category:'missing',
  title:'缺少SOP计划量、月结交车锁单量',missing_metrics:['sop_plan','locked_orders'],
  missing_labels:{sop_plan:'SOP计划量',locked_orders:'月结交车锁单量'}})];
await page.load();
assert.match(markup,/缺少月结交车锁单量/);
assert.doesNotMatch(markup,/缺少SOP计划量/);
await click('issue','both');
assert.doesNotMatch(dialog,/SOP计划量/);
await change('only-issues',false);
detail.targets[0].level='version';
await page.load();
assert.doesNotMatch(markup,/官方销量预测偏差|要货计划/);
detail.targets[0].level='model';
historic.values.supply_plan=1600;
historic.values.supply_actual=1600;
historic.alert_inputs={month_end_supply_plan:{quantity:2000,dates:['2026-11-30'],record_ids:['original']}};
historic.time_slices.supply_plan={as_of:'2026-12-01',record_ids:['later'],slices:[
  {quantity:1600,as_of:'2026-12-01',record_ids:['later']},{quantity:2000,as_of:'2026-11-30',record_ids:['original']}]};
detail.result.issues=[raw[0],alert({id:'delivery',type:'supply_actual_shortfall',view:'supply',title:'供应兑现不足'})];
await click('result-filter','supply');
assert.match(markup,/月末供应计划.*>2000</);
await click('cell','0:month_end_supply_plan');
assert.match(dialog,/2026-11-30 · 2000.*本次采用.*供应兑现不足/);
assert.doesNotMatch(dialog,/资料冲突-sop_plan/);
await click('cell','0:supply_gap');
assert.match(dialog,/资料冲突-sop_plan/);
assert.doesNotMatch(dialog,/供应兑现不足/);
historic.values.supply_plan=2000;
await page.load();
assert.doesNotMatch(markup,/month_end_supply_plan/);
detail.result.issues=[alert({id:'missing-both',view:'supply',type:'missing_data',title:'缺少供应计划、实际供应量',
  missing_metrics:['supply_plan','supply_actual']})];
await page.load();
await click('cell','0:supply_gap');
assert.match(dialog,/缺少供应计划/);
assert.doesNotMatch(dialog,/实际供应量/);
console.log('PASS: reconciliation navigation, filters, forecast formulas, monthly finalization and saving current batches from history.');
