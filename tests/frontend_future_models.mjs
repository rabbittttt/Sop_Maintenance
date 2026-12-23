import assert from 'node:assert/strict';
import {randomUUID,randomFillSync} from 'node:crypto';
import vm from 'node:vm';

const nodes=new Map(),storage=new Map(),requests=[];
const element=()=>({innerHTML:'',textContent:'',value:'',focus(){},setAttribute(){},removeAttribute(){},replaceChildren(){this.innerHTML='';},open:false});
for(const selector of ['#app','#page-tools','#grid-error','#current-time','#page-title','#owner-btn','#edit-dialog'])nodes.set(selector,element());
const initial={current_month:'2026-10',plan_end:'2027-12',now:'2026-10-30T12:00:00+08:00',meta:{},
 settings:{generation_mode:'summary'},generation_view:{mode:'summary',hierarchy:true,rule_signature:'rule'},
 products:[{id:'known',brand:'享界',model:'已有车型 2026款',version:'Max',active:true,revision:1}],plans:[],sales:[],model_sales:[],receipts:[],
 generation_members:{products:[],plans:[],sales:[],model_sales:[],groups:[]},workbook_sync:{status:'absent'}};
let serverState=structuredClone(initial),result;
const context=vm.createContext({initial:structuredClone(initial),
 document:{querySelector:s=>nodes.get(s)||null,querySelectorAll:()=>[]},
 localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)},
 crypto:{randomUUID,getRandomValues:a=>randomFillSync(a)},clearTimeout(){},setTimeout(callback){callback();},
 fetch:async(path,options={})=>{
  requests.push({path,body:options.body?JSON.parse(options.body):null});
  if(path==='/api/plans/batch-edit')return {ok:true,status:200,json:async()=>result};
  if(path==='/api/state')return {ok:true,status:200,json:async()=>structuredClone(serverState)};
  throw Error('Unexpected request '+path);
 }});
import {dashboardSource as source} from './dashboard_source.mjs';
vm.runInContext(source.split("document.addEventListener('click'")[0],context);
const run=code=>vm.runInContext(code,context),plain=value=>JSON.parse(JSON.stringify(value));
run("let searchTimer;state=initial;owner='测试';metric='locked_orders';toast=()=>{};openDialog=()=>{throw Error('unexpected modal')};indexData();planning()");
const html=()=>nodes.get('#app').innerHTML;
const addButtonCount=markup=>(markup.match(/data-action="grid-add"/g)||[]).length;
const assertInlineAdditions=expected=>{
  const markup=html();
  const titlebar=nodes.get('#page-tools').innerHTML;
  const toolbar=markup.match(/<section class="grid-toolbar"[\s\S]*?<\/section>/)?.[0]||'';
  assert.doesNotMatch(markup,/data-action="add-model"/);
  assert.equal(addButtonCount(titlebar),0,'The page header has no duplicate model-creation entry.');
  assert.equal(addButtonCount(toolbar),0,'The maintenance toolbar has no duplicate entry.');
  const brandRows=[...markup.matchAll(/<tr\b[^>]*class="[^"]*\bgroup-row\b[^"]*"[^>]*>[\s\S]*?<\/tr>/g)].map(match=>match[0]).join('');
  assert.equal(addButtonCount(brandRows),expected,'New models are added only from brand rows.');
  const entryBrands=[...brandRows.matchAll(/data-new-model-brand="([^"]*)"/g)].map(match=>match[1]);
  assert.equal(new Set(entryBrands).size,expected,'Each brand has one entry, even when locks and versions are visible.');
  assert.equal(addButtonCount(markup),expected);
};
assert.doesNotMatch(html(),/data-action="(?:add-model|grid-add)"/,'Reading the table does not show model-creation buttons.');
assert.equal(run("writeActions.has('add-model')"),false);
assert.equal(run("writeActions.has('grid-add')"),true);
run("state={...initial,products:[...initial.products,{...initial.products[0],id:'second',model:'另一车型 2027款'},{...initial.products[0],id:'other-brand',brand:'智界'}]};showLocks=true;bulkExpansion.versions=true;indexData();planning();bulkPlan()");
assertInlineAdditions(2);
assert.match(html(),/data-new-model-brand="智界"/);
run('gridDraft=null;state=initial;showLocks=false;bulkExpansion.versions=false;indexData()');
run("brand='享界';model='已有车型 2026款';query='Max';planning()");
await run("handleAction('bulk-plan',{})");
assertInlineAdditions(1);
assert.match(html(),/data-new-model-brand="享界"/);
await run("handleAction('grid-add',{dataset:{newModelBrand:'享界'}})");
assert.equal(run("[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual).brand"),'享界','The new model inherits the current row brand.');
assert.equal(run("[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual).model"),'','A new model does not reuse the old model name.');
assert.match(html(),/data-new-row=/);
assertInlineAdditions(1);
run("const newModel=[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual);newModel.brand='智界';newModel.model='筹备车型 2027款';newModel.values['2027-03']='123'");
const payload=plain(run('gridPayload()'));
assert.equal(payload.entries.length,1);assert.equal(payload.entries[0].plan_level,'model');
assert.equal(payload.entries[0].version,'车型总量（不分版本）');
assert.deepEqual(payload.entries[0].plans,[{month:'2027-03',sop:123}]);
assert.equal(payload.changes.length,0);assert.equal(payload.catalog_changes.length,0);
const manual={id:'manual-future',brand:'智界',model:'筹备车型 2027款',version:'车型总量（不分版本）',plan_level:'model',
 source_backed:false,source_present:false,active:true,revision:1,start_month:'2026-10'};
serverState={...structuredClone(initial),products:[...initial.products,manual],plans:[{product_id:manual.id,month:'2027-03',sop:123,revision:1}]};
result={ok:true,created_count:1,saved_count:1,entry_ids:{[payload.entries[0].client_id]:manual.id}};
await run('saveGrid()');
assert.equal(run('gridDraft'),null);assert.equal(run('brand'),'');assert.equal(run('model'),'');assert.equal(run('query'),'');
assert.match(nodes.get('#app').innerHTML,/筹备车型 2027款/,'The saved model is not hidden by the previous model/search filters.');
assert.equal(run("sumPlan(products(),'2027-03','sop').value"),123);
assert.equal(run("sumSales([state.products.find(p=>p.id==='manual-future')],'2027-03',salesIndex,true).value"),null);
assert.doesNotMatch(html(), /data-expand="智界\|筹备车型 2027款"/, 'A model without children has no expand action.');
assert.match(html(), /data-expand="享界\|已有车型 2026款"/);
assert.doesNotMatch(html(), /<(?:em|small)>(?:车型计划|汇总计划|\d+(?:版本|车型|个单代际))<\//);
assert.equal(run('state.sales.length'),0);assert.equal(run('state.model_sales.length'),0);
assert(!requests.some(r=>r.path.includes('plan-workbook')),'Creating a future model must not require a maintenance workbook.');

// New Wenjie models remain discoverable even if the old display toggle was off.
run("showWenjie=false;brand='享界';query='Max';model='已有车型 2026款';planning()");
await run("handleAction('bulk-plan',{})");
await run("handleAction('grid-add',{dataset:{newModelBrand:'享界'}})");
run("const wenjie=[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual);wenjie.brand='问界';wenjie.model='筹备车型 2028款';wenjie.values['2027-04']='8'");
const second=plain(run('gridPayload()'));
serverState={...structuredClone(serverState),products:[...serverState.products,{...manual,id:'manual-wenjie',brand:'问界',model:'筹备车型 2028款'}],
 plans:[...serverState.plans,{product_id:'manual-wenjie',month:'2027-04',sop:8,revision:1}]};
result={ok:true,created_count:1,saved_count:1,entry_ids:{[second.entries[0].client_id]:'manual-wenjie'}};
await run('saveGrid()');
assert.equal(run('showWenjie'),true);assert.equal(storage.get('sop-show-wenjie'),'true');
assert.match(nodes.get('#app').innerHTML,/筹备车型 2028款/);

// A brand-row action stays with its brand when a single model is renamed in the draft.
run("state={...initial};gridDraft=null;hiddenRows={};brand='';model='';query='';indexData();planning();access.canManageModels=true;bulkPlan();gridEditModel('享界|已有车型 2026款');gridChangeModel('享界|已有车型 2026款','brand','尊界')");
await run("handleAction('grid-add',{dataset:{newModelBrand:'享界'}})");
assert.equal(run("[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual).brand"),'享界');

// Expanding a summary shows one root entry, without duplicates on member rows.
run("const fixtureSummaryName='享界 组合 2027款汇总';state={...initial,products:[{...initial.products[0],id:'summary-root',model:'组合 2027款',version:modelPlanLabel,plan_level:'model',summary_generation:fixtureSummaryName}],generation_members:{...initial.generation_members,products:[{...initial.products[0],id:'summary-child',parent_generation:fixtureSummaryName}]}};gridDraft=null;hiddenRows={};brand='';model='';query='';bulkExpansion={versions:true,generations:true};indexData();planning();bulkPlan()");
assertInlineAdditions(1);
assert.match(html(),/已有车型 2026款/,'The expanded member model remains present.');
assert.match(html(),/data-new-model-brand="享界"/);
await run("handleAction('grid-add',{dataset:{newModelBrand:'享界'}})");
assert.equal(run("[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual).brand"),'享界');
assert.equal(run("[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual).parent_generation"),undefined,'The new model stays independent of the member hierarchy.');
run('bulkExpansion={versions:null,generations:null}');

// Empty, hidden and filtered catalogs keep exactly one entry inside the table.
for(const setup of [
  "state={...initial,products:[],plans:[]}",
  "state={...initial};hiddenRows[rowViewKey('brand','享界')]='享界'",
  "state={...initial};hiddenRows[rowViewKey('model','享界|已有车型 2026款')]='已有车型 2026款'",
  "state={...initial};brand='享界';query='没有匹配项'",
]){
  run("gridDraft=null;hiddenRows={};brand='';model='';query='';"+setup+";indexData();planning()");
  assert.doesNotMatch(html(),/data-action="(?:add-model|grid-add)"/);
  await run("handleAction('bulk-plan',{})");
  assertInlineAdditions(1);
  await run("handleAction('grid-add',{dataset:{newModelBrand:brand}})");
  assert.equal(run("[...gridDraft.rows.values()].filter(r=>r.isNew&&!r.virtual).length"),1);
  assert.equal(run("[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual).isModel"),true);
}
console.log('PASS: maintenance-only brand-row creation accepts future totals without sales/versions, preserves blank locks, clears stale filters and keeps a single table fallback.');
