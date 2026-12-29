import assert from 'node:assert/strict';
import vm from 'node:vm';

import {dashboardSource as source} from './dashboard_source.mjs';
const context = vm.createContext({ localStorage: { getItem: () => '' } });
vm.runInContext(source.split("document.addEventListener('click'")[0], context);
vm.runInContext(`
  state = { products: [{id:'a',generation:'g'},{id:'b',generation:'g'}],
    model_sales: [{generation:'g',month:'2026-08',metric:'locked_orders',value:200}],
    current_month:'2026-10', plan_end:'2027-12', sales:[], history_months:['2026-08','2026-09'],months:['2026-10'] };
  metric = 'locked_orders';
`, context);
const get = expression => JSON.parse(JSON.stringify(vm.runInContext(expression, context)));
assert.deepEqual(get("sumSales(state.products,'2026-08')"),
  {value:200,known:2,total:2,model_reference:true});
assert.deepEqual(get("sumPlan(state.products,'2026-08','sop')"),
  {value:null,known:0,total:2});
vm.runInContext("planIndex.set('a|2026-08',{sop:0,forecast:80})", context);
assert.deepEqual(get("sumPlan(state.products,'2026-08','sop')"),
  {value:0,known:1,total:2});
vm.runInContext("planIndex.set('b|2026-08',{sop:50,forecast:90})", context);
assert.deepEqual(get("sumPlan(state.products,'2026-08','sop')"),
  {value:50,known:2,total:2});
assert.deepEqual(get("sumPlan(state.products,'2026-08','forecast')"),
  {value:170,known:2,total:2});
assert.equal(get("sumSales([state.products[0]],'2026-08').value"), null);
assert.equal(get("sumPlan(state.products,'2026-09','sop').value"), null);
const row = get("planRow(state.products,'合计','total','',['2026-08'])");
assert.match(row, /history-cell number[^]*?200/);
assert.match(row, /sop-cell number past-month history-plan" title="已过去月份，当前显示历史SOP计划（尚无入库实绩）">50<\/td>/);
assert.doesNotMatch(row, /<sup\b|†/);
// All version locks precede all version plans, and historical quantities remain visible.
vm.runInContext(`
  state.products = [
    {id:'a',generation:'g',model:'M5',version:'Max'},
    {id:'b',generation:'g',model:'M5',version:'Max+'},
    {id:'c',generation:'g',model:'M5',version:'Ultra'}
  ];
  salesIndex = new Map([['a|2026-08|locked_orders',11],['b|2026-08|locked_orders',22],['c|2026-08|locked_orders',33]]);
`, context);
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,true).value"),200,
  'The full model keeps its 交车锁单 row even though 11+22+33 differs.');
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,false).value"),66,
  'Version structure uses the version quantities without replacing the model lock value.');
const detail = get("planVersionRows(state.products,['2026-08','2026-09'])");
const detailRows = [...detail.matchAll(/<tr\b[^]*?<\/tr>/g)].map(m=>m[0]);
assert.equal(detailRows.length, 6);
assert.deepEqual(detailRows.map(r=>r.match(/data-plan-metric="([^"]+)"/)[1]),
  ['locks','locks','locks','sop','sop','sop']);
assert.deepEqual(detailRows.map(r=>r.match(/data-version="([^"]+)"/)[1]), ['a','b','c','a','b','c']);
for(const r of detailRows) assert.equal((r.match(/class="(?:history|sop)-cell number past-month(?: history-plan)?"/g)||[]).length, 2);
assert.ok(detailRows.every(r=>!r.includes('data-edit=')));
assert.match(detailRows[3], /history-plan" title="已过去月份，当前显示历史SOP计划（尚无入库实绩）">0<\/td>/);
assert.match(detailRows[4], /history-plan" title="已过去月份，当前显示历史SOP计划（尚无入库实绩）">50<\/td>/);
assert.match(detailRows[5], /计划量只读"><span class="missing">—<\/span><\/td>/);
vm.runInContext("state.products.push({id:'model-total',model:'M5',version:modelPlanLabel,plan_level:'model'});planIndex.set('model-total|2026-08',{sop:100})",context);
assert.equal(get("sumPlan(state.products,'2026-08','sop').value"),100);
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,true).value"),200,'Adding model plans must preserve the model lock source');
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,false).value"),66,'Model plan records never become version lock records');
assert.equal((get("planVersionRows(state.products,['2026-08'])").match(/<tr\b/g)||[]).length,6);
vm.runInContext("state.products.pop();planIndex.delete('model-total|2026-08')",context);
const frozen=get(`(() => {
  const {months,products,groups}=snapshotMatrix({products:[{id:'a'}],meta:{months:['2026-10']},
    plans:[{product_id:'old-version',month:'2026-09',sop:0,forecast:8}]});
  return {months,products,old:groups.get('old-version').get('2026-09'),hasCurrent:groups.has('a')};
})()`);
assert.deepEqual(frozen.months,['2026-09','2026-10']);
assert.deepEqual(frozen.products.map(p=>p.id),['a','old-version']);
assert.deepEqual(frozen.old,
  {product_id:'old-version',month:'2026-09',sop:0,forecast:8});
assert.equal(frozen.hasCurrent,false);

// A long snapshot grows on scroll. Printing or searching adds all remaining rows once.
{
  const panel={innerHTML:''};
  const scroll={scrollHeight:1800,scrollTop:0,clientHeight:500,
    addEventListener(event,fn){this[event]=fn;},removeEventListener(event){delete this[event];}};
  const body={closest:()=>scroll,insertAdjacentHTML:(_,html)=>{panel.innerHTML+=html;}};
  context.document={querySelector:selector=>selector==='#snapshot-detail .plan-table'?body:panel};
  vm.runInContext(`renderSnapshot({snapshot:{kind:'backfill'},meta:{months:['2026-11']},products:[{id:'a'}],
    plans:Array.from({length:240},(_,i)=>({product_id:'v-'+i,month:'2026-09',notes:'row-'+i}))})`,context);
  assert.match(panel.innerHTML,/2026\.09/);
  assert.doesNotMatch(panel.innerHTML,/2026\.11/);
  const notes=()=>[...panel.innerHTML.matchAll(/row-(\d+)</g)].map(match=>Number(match[1]));
  const initial=notes().length;
  assert.ok(initial>0&&initial<240);
  scroll.scroll();
  assert.equal(notes().length,initial);
  scroll.scrollTop=1250;
  scroll.scroll();
  assert.ok(notes().length>initial);
  vm.runInContext("finishSnapshotRows();finishSnapshotRows()",context);
  assert.deepEqual(notes(),Array.from({length:240},(_,i)=>i));
  assert.equal(scroll.scroll,undefined);
  delete context.document;
}

// Annual totals retain known values and explicit zeros without completeness labels.
let annual=get("annualQuantity(state.products,yearMonths('2026'),'sop')");
assert.equal(annual.value,50);
assert.equal(annual.knownMonths,1);
assert.equal(annual.partial,true);
assert.equal(annual.complete,false);
assert.match(get("annualCell(state.products,yearMonths('2026'),'sop')"),/<strong>50<\/strong><\/td>/);
assert.doesNotMatch(get("annualCell(state.products,yearMonths('2026'),'sop')"),/缺项|暂无数据|数据齐全|已知|annual-partial|<small\b/);
annual=get("annualQuantity(state.products,yearMonths('2027'),'sop')");
assert.equal(annual.value,null);
assert.equal(annual.knownMonths,0);
assert.equal(annual.complete,false);
vm.runInContext("yearMonths('2027').forEach(m=>state.products.forEach(p=>planIndex.set(key(p.id,m),{sop:0})))",context);
annual=get("annualQuantity(state.products,yearMonths('2027'),'sop')");
assert.equal(annual.value,0);
assert.equal(annual.complete,true);
assert.match(get("annualCell(state.products,yearMonths('2027'),'sop')"),/<strong>0<\/strong><\/td>/);
vm.runInContext("salesIndex=new Map()",context);
annual=get("annualQuantity(state.products,yearMonths('2026'),'locks')");
assert.equal(annual.value,200);
assert.equal(annual.knownMonths,1);
assert.equal(annual.complete,false);
assert.equal(annual.model_reference,true);
assert.doesNotMatch(get("annualCell(state.products,yearMonths('2026'),'locks')"), /<sup\b|†/);

// M+6 shows five previous months, the current month, and six future months.
assert.equal(get('range'),'rolling');
assert.deepEqual(get('months()'),['2026-05','2026-06','2026-07','2026-08','2026-09','2026-10','2026-11','2026-12','2027-01','2027-02','2027-03','2027-04']);
vm.runInContext("state.current_month='2026-12'",context);
assert.deepEqual(get('months()'),['2026-07','2026-08','2026-09','2026-10','2026-11','2026-12','2027-01','2027-02','2027-03','2027-04','2027-05','2027-06']);
assert.equal(get("annualQuantity(state.products,months(),'sop').complete"),false);
vm.runInContext("state.current_month='2027-06'",context);
assert.equal(get("annualQuantity(state.products,months(),'sop').complete"),true);
assert.match(get("annualCell(state.products,months(),'sop')"),/<strong>0<\/strong><\/td>/);
assert.doesNotMatch(get("annualCell(state.products,months(),'sop')"),/全年完整/);
vm.runInContext("state.current_month='2027-01'",context);
assert.equal(get('months()[0]'),'2026-08');
assert.equal(get('months()[5]'),'2027-01');
assert.equal(get('months().at(-1)'),'2027-07');
vm.runInContext("state.current_month='2027-07';state.plan_end='2028-01'",context);
assert.equal(get('months().at(-1)'),'2028-01');
vm.runInContext("state.current_month='2027-08';state.plan_end='2028-02'",context);
assert.equal(get('months().at(-1)'),'2028-02');
vm.runInContext("state.current_month='2026-10';state.plan_end='2027-12'",context);

// The full calendar-year input range opens history, but not months beyond the horizon.
vm.runInContext(`
  state.months=['2027-07','2028-01'];state.plan_end='2028-01';
  state.plans=[{product_id:'a',month:'2025-12',sop:0},{product_id:'a',month:'2028-04',sop:5}];
`,context);
assert.deepEqual(get('sopCalendarYears()'),['2022','2023','2024','2025','2026','2027']);
vm.runInContext("state.current_month='2027-08'",context);
assert.equal(get('sopCalendarYears().at(-1)'),'2027');
vm.runInContext("state.current_month='2027-09'",context);
assert.equal(get('sopCalendarYears().at(-1)'),'2028');
vm.runInContext("state.current_month='2026-10'",context);
assert.deepEqual(get('planYears()'),['2025','2026','2027','2028']);
assert.equal(get("isPlanMonthOpen('2025-12')"),true);
assert.equal(get("isPlanMonthOpen('2026-01')"),true);
assert.equal(get("isPlanMonthOpen('2028-01')"),true);
assert.equal(get("isPlanMonthOpen('2028-02')"),false);
assert.equal(get("isPlanMonthOpen('2028-04')"),false);
const closed=get("planVersionRows([state.products[0]],['2028-01','2028-02'])");
assert.match(closed,/data-edit="a" data-month="2028-01"/);
assert.doesNotMatch(closed,/data-edit="a" data-month="2028-02"/);
assert.match(closed,/closed-month[^]*?未开放/);

// The default page uses M+6; edits and export follow that exact visible period.
const app={innerHTML:''}, tools={innerHTML:''}, periodControl={innerHTML:''};
context.document={querySelector:s=>s==='#app'?app:s==='#page-tools'?tools:s==='#plan-period'?periodControl:null};
vm.runInContext(`
  showWenjie=true;state.products.forEach(p=>p.brand='问界');state.meta={};
  state.months=Array.from({length:22},(_,i)=>shift('2026-03',i));
  state.plan_end='2027-12';target='2026-10';planning();
`,context);
let rendered=app.innerHTML;
assert.equal([...rendered.match(/<thead>[^]*?<\/thead>/)[0].matchAll(/<th\b/g)].length,15);
assert.doesNotMatch(rendered,/annual-heading|SOP计划 · M\+6|前5个月＋当月＋未来6个月/);
assert.match(rendered,/2026\.05/);
assert.match(rendered,/2027\.04/);
assert.doesNotMatch(rendered,/12个月合计/);
assert.match(rendered,/2026总计/);
const rollingHeaders=rendered.match(/<thead>[^]*?<\/thead>/)[0];
assert.equal((rollingHeaders.match(/past-month/g)||[]).length,5);
assert.deepEqual([...rollingHeaders.matchAll(/class="month-tag">([^<]+)</g)].map(m=>m[1]),['M-5','M-4','M-3','M-2','M-1','本月','M+1','M+2','M+3','M+4','M+5','M+6']);
assert.doesNotMatch(rendered,/<h1>[^<]*年度|id="year-filter"|<sup\b|†/);
assert.equal(get('target'),'2026-10');
const exportRequests=[],exportDownloads=[];
context.fetch=async(url,options)=>{
  exportRequests.push({url,body:JSON.parse(options.body)});
  return {ok:true,blob:async()=>new Blob(['xlsx-fixture'])};
};
context.document.createElement=()=>({style:{},click(){exportDownloads.push(this.download)},remove(){}});
context.document.body={append:()=>{}};
context.URL={createObjectURL:()=> 'blob:totals-workbook',revokeObjectURL:()=>{}};
context.setTimeout=()=>{};
vm.runInContext('toast=()=>{}',context);
const rollingExport=JSON.parse(JSON.stringify(await vm.runInContext("downloadPlanExport({includeLocks:true,includeVersions:true,selectedMonths:months()})",context)));
assert.equal(rollingExport.rows.length,8);
assert.deepEqual(rollingExport.headers.filter(h=>/^\d{4}-\d{2}$/.test(h)),get('months()'));
assert.equal(exportRequests[0].url,'/api/plans/export-xlsx');
assert.deepEqual(exportRequests[0].body.months,get('months()'));
assert.deepEqual(exportRequests[0].body.rows,rollingExport.rows);
assert.deepEqual(exportRequests[0].body.annual_plans,rollingExport.annualPlans);
assert.match(exportDownloads[0],/2026-05_2027-04_12个月_版本明细\.xlsx$/);

// Annual view remains available; past styling never changes editability.
vm.runInContext(`
  range='annual';state.months.push('2027-01');state.plan_end='2027-12';
  selectPlanYear('2027');planning();
`,context);
rendered=app.innerHTML;
const headers=[...rendered.match(/<thead>[^]*?<\/thead>/)[0].matchAll(/<th\b[^]*?<\/th>/g)];
assert.equal(headers.length,15);
assert.doesNotMatch(rendered,/<h1>|annual-heading/);
assert.match(periodControl.innerHTML,/value="2027" selected>2027全年/);
assert.match(rendered,/2027总计/);
assert.doesNotMatch(rendered,/class="stats"|历史锁单参考|品牌维护进度/);
assert.equal(get('target'),'2027-01');
vm.runInContext("selectPlanYear('2026');planning()",context);
const annualHeaders=[...app.innerHTML.match(/<thead>[^]*?<\/thead>/)[0].matchAll(/<th\b[^]*?<\/th>/g)].map(m=>m[0]);
assert.equal(annualHeaders.filter(h=>h.includes('past-month')).length,9);
const pastAndEditable=get("planVersionRows([state.products[0]],['2026-08','2026-10','2026-11'])");
assert.equal((pastAndEditable.match(/class="(?:history|sop)-cell number past-month(?: history-plan)?"/g)||[]).length,2);
assert.doesNotMatch(pastAndEditable,/data-edit="a" data-month="2026-08"/);
assert.match(pastAndEditable,/data-edit="a" data-month="2026-10"/);
assert.match(pastAndEditable,/data-edit="a" data-month="2026-11"/);
const calendarExport=JSON.parse(JSON.stringify(await vm.runInContext("downloadPlanExport({includeLocks:true,includeVersions:true,selectedMonths:months()})",context)));
assert.equal(calendarExport.rows.length,8);
assert.deepEqual(calendarExport.headers.filter(h=>/^\d{4}-\d{2}$/.test(h)),get('yearMonths()'));
assert.deepEqual(exportRequests[1].body.months,get('yearMonths()'));
assert.deepEqual(exportRequests[1].body.annual_plans,calendarExport.annualPlans);
assert.match(exportDownloads[1],/2026-01_2026-12_12个月_版本明细\.xlsx$/);
// Calendar-year SOP totals include months outside the rolling window, but no next-year values.
vm.runInContext(`
  state={current_month:'2026-10',plan_end:'2027-12',meta:{},sales:[],plans:[],model_sales:[],
    products:[{id:'a',generation:'g',brand:'问界',model:'M5',version:'Max'},
              {id:'b',generation:'g',brand:'问界',model:'M5',version:'Ultra'}],
    months:Array.from({length:24},(_,i)=>shift('2026-01',i))};
  range='rolling';brand='';model='';query='';target='';planYear='';indexData();
  yearMonths('2026').forEach((m,i)=>{
    planIndex.set(key('a',m),{sop:i<4?10:20});
    planIndex.set(key('b',m),{sop:5});
  });
  yearMonths('2027').forEach(m=>state.products.forEach(p=>planIndex.set(key(p.id,m),{sop:1000})));
  planning();
`,context);
const cellList=html=>[...html.matchAll(/<(?:td|th)\b[^]*?<\/(?:td|th)>/g)].map(m=>m[0]);
const calendarSOPCells=cellList(get("planMetricRow(state.products,'M5','model','g',months(),'sop')"));
assert.equal(calendarSOPCells.length,15);
assert.match(calendarSOPCells[10],/data-plan-year="2026"[^]*?<strong>260<\/strong>/);
assert.doesNotMatch(calendarSOPCells[10],/数据齐全|<small\b/);
assert.doesNotMatch(calendarSOPCells[10],/data-edit=|data-month=/);
assert.equal(get("annualQuantity([state.products[0]],yearMonths('2026'),'sop').value"),200);
assert.match(get("calendarPlanCell([state.products[0]],'2026','sop')"),/<strong>200<\/strong>/);
assert.match(get("calendarPlanCell([state.products[1]],'2026','sop')"),/<strong>60<\/strong>/);
const calendarLockCells=cellList(get("planMetricRow(state.products,'M5','model','g',months(),'locks')"));
assert.equal(calendarLockCells.length,15);
assert.match(calendarLockCells[10],/data-plan-year="2026"/);
assert.doesNotMatch(calendarLockCells[10],/仅统计.*SOP/);
const calendarHeaders=cellList(app.innerHTML.match(/<thead>[^]*?<\/thead>/)[0]);
assert.equal(calendarHeaders.length,15);
assert.match(calendarHeaders[9],/2026\.12/);
assert.match(calendarHeaders[10],/data-plan-year="2026"/);
assert.match(calendarHeaders[11],/2027\.01/);
assert.match(calendarHeaders.at(-1),/2027\.04/);
assert.doesNotMatch(app.innerHTML,/12个月合计/);
// Missing one version/month remains partial; a complete explicit-zero year remains zero.
vm.runInContext("planIndex.delete('a|2026-01')",context);
assert.match(get("calendarPlanCell(state.products,'2026','sop')"),/<strong>250<\/strong>/);
assert.doesNotMatch(get("calendarPlanCell(state.products,'2026','sop')"),/缺项|已知|annual-partial|<small\b/);
assert.doesNotMatch(get("calendarPlanCell(state.products,'2026','sop')"),/数据齐全/);
vm.runInContext("yearMonths('2027').forEach(m=>state.products.forEach(p=>planIndex.set(key(p.id,m),{sop:0})))",context);
assert.match(get("calendarPlanCell(state.products,'2027','sop')"),/<strong>0<\/strong><\/td>/);
assert.match(get("calendarPlanCell(state.products,'2025','sop')"),/data-plan-year="2025"[^>]*><\/td>/);
assert.doesNotMatch(get("calendarPlanCell(state.products,'2025','sop')"),/暂无数据|缺项|数据齐全|<strong\b/);
// December controls the year and insertion position, including the window's two edges.
for(const [current,year,index] of [['2027-01','2026',7],['2027-05','2026',3],['2027-06','2027',14]]) {
  vm.runInContext(`state.current_month='${current}';planning()`,context);
  const cells=cellList(app.innerHTML.match(/<thead>[^]*?<\/thead>/)[0]);
  assert.equal(cells.length,15);
  assert.equal(cells.filter(c=>c.includes('data-plan-year=')).length,1);
  assert.match(cells[index],new RegExp('data-plan-year="'+year+'"'));
  assert.match(cells[index-1],new RegExp(year+'\\.12'));
}
// A future manual version must not hide the source model's known lock total.
vm.runInContext(`
  state.current_month='2026-10';state.plan_end='2027-12';state.sales=[];state.months=['2026-10'];
  state.products=[{id:'a',generation:'g',active:true},{id:'b',generation:'g',active:false},{id:'future',active:true}];
  state.model_sales=[{generation:'g',month:'2026-08',metric:'locked_orders',value:200}];
  state.plans=[];salesIndex=new Map();planIndex=new Map();
`,context);
assert.deepEqual(get("sumSales(state.products,'2026-08')"),{value:200,known:2,total:3,model_reference:true});
assert.equal(get("planMonths()[0]"),'2026-01');
assert.equal(get("planMonths().at(-1)"),'2027-12');
assert.equal(get("canEditProduct(state.products[1],'2026-09')"),false);
assert.equal(get("canEditProduct(state.products[1],'2026-10')"),false);
assert.equal(get("canEditProduct(state.products[0],'2028-01')"),false);
vm.runInContext("planIndex.set('a|2026-10',{sop:20});planIndex.set('future|2026-10',{sop:0})",context);
assert.deepEqual(get("sumPlan(state.products,'2026-10','sop')"),{value:20,known:2,total:2});
vm.runInContext("planIndex.set('b|2026-10',{sop:30})",context);
assert.deepEqual(get("sumPlan(state.products,'2026-10','sop')"),{value:50,known:3,total:3});
assert.doesNotMatch(get("planMetricRow([state.products[1]],'Max','version','b',['2026-10'],'sop')"),/data-edit=/);
vm.runInContext("planIndex.set('b|2026-09',{sop:29})",context);
const inactivePastRow=get("planMetricRow([state.products[1]],'Max','version','b',['2026-09'],'sop')");
assert.match(inactivePastRow,/history-plan" title="已过去月份，当前显示历史SOP计划（尚无入库实绩）">29<\/td>/);
assert.doesNotMatch(inactivePastRow,/data-edit=/);
// A source model with a single version has model totals, never invented version actuals.
vm.runInContext("state.products=[{id:'a',generation:'g'}]",context);
assert.equal(get("sumSales(state.products,'2026-08').value"),null);
assert.match(get("planMetricRow(state.products,'M5','model','m',['2026-08'],'locks')"),/>200<\/span>/);
assert.doesNotMatch(get("planMetricRow(state.products,'Max','version','a',['2026-08'],'locks')"),/>200</);
// Later introductions must not turn a complete earlier year into a missing plan.
vm.runInContext(`
  state.products=[{id:'a',generation:'g',active:true},{id:'future',active:true,start_month:'2027-01'}];
  planIndex=new Map();yearMonths('2026').forEach(m=>planIndex.set(key('a',m),{sop:10}));
`,context);
assert.equal(get("annualQuantity(state.products,yearMonths('2026'),'sop').value"),120);
assert.equal(get("annualQuantity(state.products,yearMonths('2026'),'sop').complete"),true);
assert.equal(get("canEditProduct(state.products[1],'2026-12')"),false);
assert.equal(get("canEditProduct(state.products[1],'2027-01')"),true);
vm.runInContext("planIndex.set('future|2026-09',{sop:4})",context);
assert.equal(get("annualQuantity(state.products,yearMonths('2026'),'sop').value"),124);
assert.equal(get("canEditProduct(state.products[1],'2026-09')"),false);
// Source renaming keeps old-generation model history accessible without duplicate version values.
vm.runInContext(`
  state.products=[{id:'a',generation:'new',source_generations:['g','new']}];
  state.model_sales=[{generation:'g',month:'2026-08',metric:'locked_orders',value:200},{generation:'new',month:'2026-09',metric:'locked_orders',value:230}];
`,context);
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,true).value"),200);
assert.equal(get("sumSales(state.products,'2026-09',salesIndex,true).value"),230);
vm.runInContext("salesIndex.set('a|2026-08|locked_orders',30)",context);
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,false).value"),30);
vm.runInContext("salesIndex=new Map();state.model_sales.push({generation:'new',month:'2026-08',metric:'locked_orders',value:200})",context);
assert.deepEqual(get("sumSales(state.products,'2026-08',salesIndex,true)"),{value:null,known:0,total:1,reference_conflict:true});
assert.match(get("planMetricRow(state.products,'M5','model','m',['2026-08'],'locks')"),/来源冲突/);
// A model-only sheet has no version row on which to hang its observation.
vm.runInContext("state.products=[{id:'total',plan_level:'model',model_lock_generation:'g'}]",context);
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,true).value"),200);
assert.equal(get("sumSales(state.products,'2026-08',salesIndex,false).value"),null);
// A saved hidden choice is explicit; after enabling locks and expanding M5,
// source version quantities appear in the rolling view while absent months stay blank.
const screen = {innerHTML:''}, options = {innerHTML:''};
const screenContext = vm.createContext({
  localStorage:{getItem:key=>key==='sop-show-locks-v2'?'false':null},
  document:{querySelector:selector=>selector==='#app'?screen:selector==='#plan-options'?options:null},
});
vm.runInContext(source.split("document.addEventListener('click'")[0],screenContext);
vm.runInContext(`
  state={current_month:'2026-10',plan_end:'2027-12',plans:[],history_months:['2026-05','2026-08'],
    meta:{version_lock_basis:'source_version_quantity',quality:[]},
    products:[
      {id:'a',brand:'问界',model:'M5',version:'Max',generation:'g',active:true},
      {id:'b',brand:'问界',model:'M5',version:'Ultra',generation:'g',active:true}
    ],
    sales:[
      {product_id:'a',month:'2026-05',metric:'locked_orders',value:33},
      {product_id:'b',month:'2026-05',metric:'locked_orders',value:77},
      {product_id:'a',month:'2026-08',metric:'locked_orders',value:44}
    ],
    model_sales:[{generation:'g',month:'2026-05',metric:'locked_orders',value:253}]
  };
  showWenjie=true;metric='locked_orders';indexData();planning();
`,screenContext);
assert.doesNotMatch(options.innerHTML,/toggle-hide-|不显示/);
assert.doesNotMatch(options.innerHTML,/data-action="toggle-(?:version-)?locks"[^>]* checked/);
assert.doesNotMatch(screen.innerHTML,/data-version="a"[^>]*data-plan-metric="locks"/);
vm.runInContext("showLocks=true;versionDisplay.locks=true;rowExpansion.set('问界|M5',true);planning()",screenContext);
assert.match(options.innerHTML,/data-action="toggle-locks" aria-label="锁单到车型" checked/);
assert.match(options.innerHTML,/data-action="toggle-version-locks" aria-label="锁单到版本" checked/);
assert.match(vm.runInContext('sourceDates()',screenContext),/版本锁单来源月 <strong>2026\.08<\/strong>/);
assert.match(screen.innerHTML,/data-plan-metric="locks" data-version="a"[^]*?版本原值">33<\/td>/);
assert.match(screen.innerHTML,/data-plan-metric="locks" data-version="b"[^]*?版本原值">77<\/td>/);
assert.match(screen.innerHTML,/源表暂无该月版本锁单数/);
vm.runInContext(`
  var saves=0,closedAfterSave=0,saveMessages=[];
  api=async()=>{saves++;return {ok:true}};
  closeDialog=()=>{closedAfterSave++};load=async()=>{throw new Error('connection unavailable')};
  toast=message=>saveMessages.push(message);localStorage.setItem=()=>{};
`,context);
await vm.runInContext("saveCatalog([{brand:'A',model:'New',version:'Max'}],'test')",context);
assert.equal(get('saves'),1);
assert.equal(get('closedAfterSave'),1);
assert.match(get('saveMessages[0]'),/目录已保存.*无需重复提交/);
// Verify the 6 SOP-plan control & display behaviors.
const controlsApp={innerHTML:''},controlsTools={innerHTML:''},controlsPeriod={innerHTML:''},controlsPrimary={innerHTML:''},controlsOptions={innerHTML:''};
const controlsContext=vm.createContext({
  localStorage:{getItem:()=>null,setItem:()=>{}},
  document:{querySelectorAll:()=>[],querySelector:s=>({'#app':controlsApp,'#page-tools':controlsTools,'#plan-period':controlsPeriod,'#primary-actions':controlsPrimary,'#plan-options':controlsOptions})[s]||null},
});
vm.runInContext(source.split("document.addEventListener('click'")[0],controlsContext);
vm.runInContext(`
  state={current_month:'2026-10',plan_end:'2027-12',plans:[{product_id:'a',month:'2026-10',sop:100},{product_id:'b',month:'2026-10',sop:50}],
    history_months:['2026-09'],meta:{quality:[]},sales:[],model_sales:[],
    products:[
      {id:'a',brand:'智界',model:'R7 2026款',version:'Pro',generation:'智界 R7 2026款',active:true},
      {id:'b',brand:'智界',model:'R7 2026款',version:'Max',generation:'智界 R7 2026款',active:true}
    ],
    committee:{current_period:'2026-09',base_revision:'1',plan_months:['2026-10'],amounts:[
      {level:1,model_key:'智界|R7 2026款',brand:'智界',model:'R7 2026款',month:'2026-10',sop:150,versions:{a:100,b:50}},
      {level:2,model_key:'智界|R7 2026款',brand:'智界',model:'R7 2026款',month:'2026-10',sop:160,versions:{a:110,b:50}}
    ]}
  };
  range='rolling';planYear='';brand='';model='';query='';gridDraft=null;
  rowExpansion.set('智界|R7 2026款',true);
  brandCommitteeLevels=[true,false,false];
  showCommitteeLevels=[false,true,false];versionCommitteeLevels=[false,true,false];
  indexData();planning();
`,controlsContext);
assert.doesNotMatch(controlsPrimary.innerHTML,/data-action="import-plan"|data-action="plan-template"/);
assert.doesNotMatch(controlsTools.innerHTML,/data-action="import-plan"|data-action="plan-template"/);
assert.match(controlsPeriod.innerHTML,/id="range-filter"[^]*?value="rolling"[^>]*>M\+6[^]*?value="2026"\s*>2026全年[^]*?value="2027"\s*>2027全年/);
assert.doesNotMatch(controlsTools.innerHTML,/id="range-filter"|id="year-filter"/);
assert.match(controlsApp.innerHTML,/data-committee-level="1" data-committee-brand="智界"/);
assert.doesNotMatch(controlsApp.innerHTML,/data-committee-level="2" data-committee-brand="智界"/);
assert.doesNotMatch(controlsApp.innerHTML,/data-committee-level="1" data-committee-model="智界\|R7 2026款"/);
assert.match(controlsApp.innerHTML,/data-committee-level="2" data-committee-model="智界\|R7 2026款"/);
assert.match(controlsApp.innerHTML,/data-committee-level="2" data-committee-version="a"[^]*?110/);
assert.match(controlsApp.innerHTML,/data-committee-level="2" data-committee-version="b"[^]*?50/);
vm.runInContext(`gridDraft={rows:new Map(),modelRows:new Map(),owner:'测试',reason:'维护',mode:'detail',signature:'',saving:false,uncertain:false,request:null,error:'',historicalReceiptCorrection:false,committee:null};planning();`,controlsContext);
assert.match(controlsPrimary.innerHTML,/data-action="plan-template"[^]*?模板/);
assert.match(controlsPrimary.innerHTML,/data-action="import-plan"[^]*?导入/);

// Verify 到品牌 / 到车型 / 到版本 toggles are fully independent for both metrics and committee levels.
const indApp={innerHTML:''},indTools={innerHTML:''},indPeriod={innerHTML:''},indPrimary={innerHTML:''},indOptions={innerHTML:''};
const indStorage=new Map();
const indContext=vm.createContext({
  localStorage:{getItem:k=>indStorage.get(k)??null,setItem:(k,v)=>indStorage.set(k,String(v))},
  document:{querySelectorAll:()=>[],querySelector:s=>({'#app':indApp,'#page-tools':indTools,'#plan-period':indPeriod,'#primary-actions':indPrimary,'#plan-options':indOptions})[s]||null},
});
vm.runInContext(source.split("document.addEventListener('click'")[0],indContext);
vm.runInContext(`
  state={current_month:'2026-10',plan_end:'2027-12',plans:[{product_id:'a',month:'2026-10',sop:100},{product_id:'b',month:'2026-10',sop:50}],
    history_months:['2026-09'],meta:{quality:[]},
    sales:[{product_id:'a',month:'2026-09',metric:'locked_orders',value:11}],
    model_sales:[{generation:'智界 R7 2026款',month:'2026-09',metric:'locked_orders',value:22}],
    demand_plans:[{brand:'智界',model:'R7 2026款',month:'2026-10',quantity:88}],
    plan_metrics:[
      {brand:'智界',model:'R7 2026款',month:'2026-10',metric:'demand_plan',quantity:88,versions:{a:33}},
      {brand:'智界',model:'R7 2026款',month:'2026-10',metric:'monthly_stock',quantity:44,versions:{a:15}},
    ],
    products:[
      {id:'a',brand:'智界',model:'R7 2026款',version:'Pro',generation:'智界 R7 2026款',active:true},
      {id:'b',brand:'智界',model:'R7 2026款',version:'Max',generation:'智界 R7 2026款',active:true}
    ],
    committee:{current_period:'2026-09',base_revision:'1',plan_months:['2026-10'],amounts:[
      {level:1,model_key:'智界|R7 2026款',brand:'智界',model:'R7 2026款',month:'2026-10',sop:150,versions:{a:100,b:50}},
      {level:2,model_key:'智界|R7 2026款',brand:'智界',model:'R7 2026款',month:'2026-10',sop:160,versions:{a:110,b:50}}
    ]}
  };
  range='rolling';planYear='';brand='';model='';query='';gridDraft=null;metric='locked_orders';
  showLocks=true;showDemand=true;showStock=true;
  brandDisplay={locks:true,demand:true,stock:true};
  versionDisplay={locks:false,demand:false,stock:false};
  brandCommitteeLevels=[false,false,false];
  showCommitteeLevels=[true,false,false];
  versionCommitteeLevels=[false,false,false];
  rowExpansion.set('智界|R7 2026款',true);
  indexData();planning();
`,indContext);
// 1. Metric checkboxes: checking 到版本 keeps 到车型 checked, and unchecking 到车型 keeps 到版本 checked and rendered.
for(const key of ['locks','demand','stock']){
  await vm.runInContext(`handleAction('toggle-version-${key}',{})`,indContext);
  assert.equal(vm.runInContext(`versionDisplay.${key}`,indContext),true,`${key} 到版本 should turn on`);
  assert.equal(vm.runInContext(`show${key[0].toUpperCase()+key.slice(1)}`,indContext),true,`${key} 到车型 must stay on`);
}
assert.match(indOptions.innerHTML,/data-action="toggle-locks"[^>]* checked/);
assert.match(indOptions.innerHTML,/data-action="toggle-version-locks"[^>]* checked/);
assert.match(indOptions.innerHTML,/data-action="toggle-demand"[^>]* checked/);
assert.match(indOptions.innerHTML,/data-action="toggle-version-demand"[^>]* checked/);
assert.match(indOptions.innerHTML,/data-action="toggle-stock"[^>]* checked/);
assert.match(indOptions.innerHTML,/data-action="toggle-version-stock"[^>]* checked/);
for(const key of ['locks','demand','stock']){
  await vm.runInContext(`handleAction('toggle-${key}',{})`,indContext);
  assert.equal(vm.runInContext(`show${key[0].toUpperCase()+key.slice(1)}`,indContext),false,`${key} 到车型 should turn off`);
  assert.equal(vm.runInContext(`versionDisplay.${key}`,indContext),true,`${key} 到版本 must stay on`);
  assert.equal(vm.runInContext(`brandDisplay.${key}`,indContext),true,`${key} 到品牌 must stay on`);
}
assert.match(indApp.innerHTML,/data-plan-metric="locks" data-version="a"/);
assert.match(indApp.innerHTML,/data-plan-metric="demand" data-version="a"/);
assert.match(indApp.innerHTML,/data-plan-metric="stock" data-version="a"/);
assert.doesNotMatch(indApp.innerHTML,/<tr class="model-row metric-(?:lock|demand|stock)-row"/);
assert.match(indApp.innerHTML,/<tr class="group-row metric-(?:lock|demand|stock)-row"/);
// 2. Committee checkboxes: 到品牌 / 到车型 / 到版本 are all independent.
await vm.runInContext(`handleAction('toggle-committee',{dataset:{committeeScope:'version',committeeLevel:'1'}})`,indContext);
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify([brandCommitteeLevels,showCommitteeLevels,versionCommitteeLevels])',indContext)),[[false,false,false],[true,false,false],[true,false,false]]);
await vm.runInContext(`handleAction('toggle-committee',{dataset:{committeeScope:'brand',committeeLevel:'2'}})`,indContext);
await vm.runInContext(`handleAction('toggle-committee',{dataset:{committeeScope:'model',committeeLevel:'1'}})`,indContext);
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify([brandCommitteeLevels,showCommitteeLevels,versionCommitteeLevels])',indContext)),[[false,true,false],[false,false,false],[true,false,false]]);
assert.doesNotMatch(indApp.innerHTML,/data-committee-level="1" data-committee-model="智界\|R7 2026款"/);
assert.match(indApp.innerHTML,/data-committee-level="1" data-committee-version="a"[^]*?100/);
assert.match(indApp.innerHTML,/data-committee-level="2" data-committee-brand="智界"/);
// 3. Saved views: independentDisplayLevels preserves independent flags; legacy configs intersect safely.
const savedInd=JSON.parse(vm.runInContext('JSON.stringify(savedDisplayOptions(viewConfig()))',indContext));
assert.equal(savedInd.showLocks,false);
assert.equal(savedInd.versionDisplay.locks,true);
assert.deepEqual(savedInd.showCommitteeLevels,[false,false,false]);
assert.deepEqual(savedInd.versionCommitteeLevels,[true,false,false]);
assert.deepEqual(savedInd.brandCommitteeLevels,[false,true,false]);
const legacyInd=JSON.parse(vm.runInContext("JSON.stringify(savedDisplayOptions({showLocks:false,showDemand:true,showStock:false,versionDisplay:{locks:true,demand:true,stock:true},showCommitteeLevels:[false,true,false],versionCommitteeLevels:[true,true,false]}))",indContext));
assert.deepEqual(legacyInd.versionDisplay,{locks:false,demand:true,stock:false});
assert.deepEqual(legacyInd.versionCommitteeLevels,[false,true,false]);
// 4. Legacy localStorage migration vs v2 independent persistence.
const migrateLegacy=vm.createContext({localStorage:{getItem:k=>({
  'sop-show-locks-v2':'false',
  'sop-version-metrics':JSON.stringify({locks:true,demand:false,stock:false}),
  'sop-show-committee-levels':'[false,true,false]',
  'sop-show-committee-version-levels':'[true,true,false]',
})[k]??null}});
vm.runInContext(source.split("document.addEventListener('click'")[0],migrateLegacy);
assert.equal(vm.runInContext('versionDisplay.locks',migrateLegacy),false);
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(versionCommitteeLevels)',migrateLegacy)),[false,true,false]);
const keepV2=vm.createContext({localStorage:{getItem:k=>({
  'sop-show-locks-v2':'false',
  'sop-version-metrics-v2':JSON.stringify({locks:true,demand:false,stock:true}),
  'sop-show-committee-levels':'[false,false,false]',
  'sop-show-committee-version-levels-v2':'[true,false,false]',
})[k]??null}});
vm.runInContext(source.split("document.addEventListener('click'")[0],keepV2);
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(versionDisplay)',keepV2)),{locks:true,demand:false,stock:true});
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(versionCommitteeLevels)',keepV2)),[true,false,false]);

// Verify #edit-dialog catalog buttons (维护/关联来源/停用车型/删除车型) dispatch normally, while gridDraft still blocks outside actions.
let clickHandler=null;
const clickContext=vm.createContext({
  localStorage:{getItem:()=>null,setItem:()=>{}},
  document:{
    querySelectorAll:()=>[],
    querySelector:()=>null,
    addEventListener:(type,fn)=>{if(type==='click')clickHandler=fn;},
  },
});
vm.runInContext(source.split("document.addEventListener('change'")[0],clickContext);
assert.equal(typeof clickHandler,'function');
vm.runInContext(`
  var catalogCalls=[],dialogToasts=[];
  editProduct=id=>catalogCalls.push(['edit',id]);
  bindProductSource=id=>catalogCalls.push(['bind',id]);
  retireCatalogModel=id=>catalogCalls.push(['retire',id]);
  deleteCatalogModel=id=>catalogCalls.push(['delete',id]);
  toast=(msg,isErr)=>dialogToasts.push([msg,!!isErr]);
  access.canWrite=true;gridDraft=null;
`,clickContext);
const makeBtn=(dataset,inDialog)=>{
  const btn={dataset,hasAttribute:()=>false,closest:s=>s==='button'?btn:s==='#edit-dialog'&&inDialog?{}:null};
  return btn;
};
for(const [attr,expected] of [['catalogEdit','edit'],['catalogBind','bind'],['catalogRetire','retire'],['catalogDelete','delete']]){
  await clickHandler({target:makeBtn({[attr]:'p1'},true)});
}
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(catalogCalls)',clickContext)),[
  ['edit','p1'],['bind','p1'],['retire','p1'],['delete','p1'],
]);
assert.equal(vm.runInContext('dialogToasts.length',clickContext),0);
vm.runInContext('gridDraft={}',clickContext);
await clickHandler({target:makeBtn({},true)});
assert.equal(vm.runInContext('dialogToasts.length',clickContext),0,'Dialog submit/choice buttons stay allowed during gridDraft.');
await clickHandler({target:makeBtn({action:'manage-products'},false)});
assert.match(vm.runInContext('dialogToasts[0][0]',clickContext),/请先保存或取消表内修改/);

console.log('PASS: dynamic catalog, product lifetimes, model locks, annual/rolling totals, aliases, export, and row alignment.');
