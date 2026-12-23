import assert from 'node:assert/strict';
import {randomUUID,randomFillSync} from 'node:crypto';
import vm from 'node:vm';

const nodes=new Map(),storage=new Map(),requests=[];
const element=()=>({innerHTML:'',textContent:'',value:'',focus(){},setAttribute(){},removeAttribute(){}});
for(const selector of ['#app','#page-tools','#plan-options','#primary-actions','#grid-error','#table-view-name','#current-time','#owner-btn'])nodes.set(selector,element());
const initial={current_month:'2026-10',plan_end:'2027-12',now:'2026-10-29',meta:{},settings:{generation_mode:'detail'},generation_view:{mode:'detail',rule_signature:'abc'},
  products:[{id:'a',brand:'享界',model:'S9 2025款',catalog_model:'S9',source_generation:'享界 S9 2025款',version:'Max',revision:3},
    {id:'b',brand:'享界',model:'S9 2026款',catalog_model:'S9',source_generation:'享界 S9 2026款',version:'Ultra',revision:2},
    {id:'sum',brand:'智界',model:'合计 2026款',version:'Max',read_only:true,revision:0}],
  plans:[{product_id:'a',month:'2026-10',sop:10,forecast:88,revision:4},{product_id:'b',month:'2026-10',sop:20,revision:5},{product_id:'b',month:'2027-12',sop:null,revision:6},
    {product_id:'a',month:'2026-09',sop:15,revision:3}],
  sales:[],model_sales:[],receipts:[],workbook_sync:{status:'absent'}};
let response=async()=>({ok:true,status:200,json:async()=>({ok:true,saved_count:1,created_count:1,deactivated_count:1})});
const account='CORP\\operator',hiddenKey=`sop-hidden-rows-v1:${encodeURIComponent(account.toLowerCase())}`;
const savedViews={views:[],active:''};
const workingHidden=()=>JSON.parse(storage.get(hiddenKey)).hidden;
async function handleViewRequest(body){
  if(body){
    assert.equal(body.owner,undefined,'The server resolves the account itself');
    if(body.action==='save'){
      const existing=savedViews.views.find(view=>view.name===body.name);
      const view={id:existing?.id??randomUUID(),name:body.name,config:body.config};
      savedViews.views=savedViews.views.filter(item=>item.id!==view.id).concat(view);
      savedViews.active=view.id;
    }else{
      assert.equal(body.action,'select');
      assert.ok(body.id===''||savedViews.views.some(view=>view.id===body.id));
      savedViews.active=body.id;
    }
  }
  return {ok:true,status:200,json:async()=>structuredClone(savedViews)};
}
const context=vm.createContext({document:{querySelector:s=>nodes.get(s)||null,querySelectorAll:()=>[]},
  localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)},crypto:{randomUUID,getRandomValues:array=>randomFillSync(array)},clearTimeout(){},initial,
  account,fetch:async(path,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;
    requests.push({path,body});
    return path==='/api/user-views'?handleViewRequest(body):response();
  }});
import {dashboardSource as source} from './dashboard_source.mjs';
vm.runInContext(source.split("document.addEventListener('click'")[0],context);
const run=code=>vm.runInContext(code,context),plain=value=>JSON.parse(JSON.stringify(value));
run("let searchTimer;state=initial;access.user=account;access.canManageModels=true;owner=account;viewStoreStatus='ready';indexData();toast=()=>{};openDialog=()=>{throw Error('unexpected modal')};");
// HTTP intranet origins may expose getRandomValues but not randomUUID.
run('crypto.randomUUID=undefined');
assert.match(run('gridUUID()'),/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
run('planning()');
const tools = nodes.get('#page-tools').innerHTML + nodes.get('#primary-actions').innerHTML, options = nodes.get('#plan-options').innerHTML;
assert.match(tools,/class="button primary small" data-action="bulk-plan"[^>]*>[\s\S]*?维护<\/button>/);
assert.equal((tools.match(/data-action="bulk-plan"/g)||[]).length,1);
assert.doesNotMatch(nodes.get('#app').innerHTML,/data-action="bulk-plan"|id="range-filter"/);
assert.doesNotMatch(tools+options+nodes.get('#app').innerHTML,/data-action="(?:sync-workbook|open-workbook|plan-settings|view-panel|view-apply)"|id="target-filter"/);
assert.match(options,/id="saved-table-view"/);
assert.match(options,/data-action="view-save"/);
assert.match(options,/data-action="rows-restore"/);
nodes.get('#table-view-name').value='初始视图';await run('saveTableView()');
const originalView=structuredClone(savedViews.views[0]);
assert.equal(requests.at(-1).path,'/api/user-views');
assert.equal(storage.has('sop-table-views-v1'),false,'A named view is saved on the server');

run('bulkPlan()');
assert.doesNotMatch(nodes.get('#app').innerHTML,/id="grid-level"/);
run("const totalId=gridDraft.modelRows.get('享界|S9 2025款');gridRow(totalId).values['2026-10']='80'");
assert.equal(plain(run('gridPayload()')).entries[0].plan_level,'model');
assert.equal(plain(run('gridPayload()')).entries[0].plans[0].sop,80);
assert.equal(initial.plans[0].sop,10,'Typing a model total must preserve the saved version plan');
const liveTotal=()=>run(`gridLineAmount(gridDraft.totalLines.find(r=>r.level==='total'),'2026-10',
  gridMonthDrafts(months(),yearMonths('2026')).get('2026-10')).value`);
assert.equal(liveTotal(),100);
run("gridRow('a').values['2026-10']='45';gridRow(totalId).values['2026-10']='0'");
assert.equal(liveTotal(),20,'A manual zero overrides unsaved versions');
run("gridRow(totalId).values['2026-10']=''");
assert.equal(liveTotal(),65,'Clearing the manual total immediately restores the edited version');
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),30,'Preview must not change the saved plan index');
run("gridDraft=null;bulkPlan();bulkExpansion.versions=true;gridRender()");
assert.match(nodes.get('#app').innerHTML,/data-grid-month="2026-10"/);
assert.doesNotMatch(nodes.get('#app').innerHTML,/data-grid-month="2026-09"/);
assert.match(nodes.get('#app').innerHTML,/计划量只读">15<\/td>/);
assert.match(nodes.get('#app').innerHTML,/id="grid-historical-receipt-correction">按实际入库量修正/);
assert.equal(run("gridPayload().historical_receipt_correction"),undefined);
run("gridDraft.historicalReceiptCorrection=true;gridRender();gridRow('a').values['2026-09']=''");
assert.match(nodes.get('#app').innerHTML,/id="grid-historical-receipt-correction" checked/);
assert.match(nodes.get('#app').innerHTML,/data-grid-id="a" data-grid-month="2026-09"[^>]*实际入库量/);
assert.match(nodes.get('#app').innerHTML,/data-grid-month="2026-09" data-grid-model="S9 2025款"/);
assert.throws(()=>run('gridPayload()'),/实际入库量必须填写非负整数/);
run("gridRow('a').values['2026-09']='0';gridRow(gridDraft.modelRows.get('享界|S9 2025款')).values['2026-09']='25'");
const correction=plain(run('gridPayload()'));
assert.equal(correction.historical_receipt_correction,'2026-10');
assert.deepEqual(correction.changes,[{product_id:'a',month:'2026-09',sop:0,revision:3,receipt_revision:0}]);
assert.deepEqual(correction.entries[0].plans,[{month:'2026-09',sop:25,receipt_revision:0}]);
run("gridRow('a').values['2026-09']='15'");
assert.equal(run("gridPayload().changes[0].sop"),15,'An explicitly reentered historical quantity can confirm the old plan');
run("state.version_receipt_actuals=[{product_id:'a',month:'2026-09',quantity:9,status:'settled',revision:8}]; state.receipt_actuals=[{model_key:'享界|S9 2025款',month:'2026-09',quantity:9,status:'settled',revision:9}]; indexData()");
assert.deepEqual(plain(run("gridPayload().changes")),[{product_id:'a',month:'2026-09',sop:15,revision:3,receipt_revision:8}]);
run("gridRow('a').values['2026-09']='9';gridRow(gridDraft.modelRows.get('享界|S9 2025款')).values['2026-09']='9'");
assert.deepEqual(plain(run("gridPayload().changes")),[]);
assert.deepEqual(plain(run("gridPayload().entries")),[]);
run("state.receipt_actuals=[];state.version_receipt_actuals=[];indexData();gridRow('a').values['2026-09']='0';gridRow(gridDraft.modelRows.get('享界|S9 2025款')).values['2026-09']='25'");
run("gridDraft.historicalReceiptCorrection=false;gridRender()");
assert.doesNotMatch(nodes.get('#app').innerHTML,/data-grid-month="2026-09"/);
assert.throws(()=>run('gridPayload()'),/已修改，请勾选/);
run("delete gridRow('a').values['2026-09'];delete gridRow(gridDraft.modelRows.get('享界|S9 2025款')).values['2026-09']");
assert.equal(run("gridPayload().historical_receipt_correction"),undefined);
assert.doesNotMatch(nodes.get('#app').innerHTML,/data-grid-group-field/);
assert.match(nodes.get('#app').innerHTML,/data-grid-edit-model="享界[|]S9 2025款"/);
assert.deepEqual(plain(run('[...gridDraft.rows.values()].filter(r=>!r.virtual).map(r=>r.id)')),['a','b']);
await assert.rejects(run('load()'),/保存或取消/);
run("gridRow('a').values['2026-10']='0';gridRow('b').values['2026-10']='';gridRow('a').version='Max 更新';");
let payload=plain(run('gridPayload()'));
assert.deepEqual(payload.changes,[{product_id:'a',month:'2026-10',sop:0,revision:4},{product_id:'b',month:'2026-10',sop:null,revision:5}]);
assert.equal(payload.catalog_changes[0].version,'Max 更新');
assert.equal(payload.changes[0].forecast,undefined);
assert.equal(payload.catalog_changes[0].model,undefined,'The visible year must not rename the source model');

run("gridRemoveRow('b');gridAddRow('享界','S9 2026款','享界|S9 2026款');const added=[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual);added.version='新增';added.values['2026-10']='3';");
run('gridDraft.historicalReceiptCorrection=true');
const newRowHtml=run("gridNewRows('享界|S9 2026款',['2026-09','2026-10'])");
assert.doesNotMatch(newRowHtml,/data-grid-month="2026-09"/);
assert.match(newRowHtml,/data-grid-month="2026-10"/);
run('gridDraft.historicalReceiptCorrection=false');
payload=plain(run('gridPayload()'));
assert.ok(payload.catalog_changes.every(c=>c.active!==false));
assert.equal(payload.changes.some(c=>c.product_id==='b'),true,'Persisted versions remain editable in a draft');
assert.equal(payload.entries[0].model,'S9 2026款');
assert.equal(payload.entries[0].plans[0].sop,3);
run("gridRow('a').values['2026-10']='-1'");
assert.throws(()=>run('gridPayload()'),/非负整数/);
run("gridRow('a').values['2026-10']='0'");

assert.equal(run("gridCellChanged(gridRow('a'),'2026-10',' 010 ')"),false);
assert.equal(run("gridQuantity('   ')"),null);
// An uncertain request locks the draft and retries exactly the same payload.
response=async()=>{throw new Error('network lost');};
await run('saveGrid()');
assert.equal(run('gridDraft.uncertain'),true);
const first=requests.at(-1).body;
run('gridAddRow()');
assert.equal(run('[...gridDraft.rows.values()].filter(r=>r.isNew&&!r.virtual).length'),1);
response=async()=>({ok:true,status:200,json:async()=>({ok:true,saved_count:1,created_count:1,deactivated_count:1,workbook_sync:{status:'pending'}})});
run('load=async()=>{}');
await run('saveGrid()');
assert.deepEqual(requests.at(-1).body,first);
assert.equal(run('gridDraft'),null);
assert.equal(run("rowHidden('version','b')"),false);
assert.equal(initial.plans[0].sop,10,'Draft values must not mutate persisted state');
assert.deepEqual(savedViews.views[0],originalView,'Saving a plan must preserve the named view');

// Named view stores hiding and filters; totals and export source remain intact.
run("hiddenRows={};hideRow('version','a','S9 Max');range='annual';planYear='2026';brand='享界';");
nodes.get('#table-view-name').value='重点车型';await run('saveTableView()');
assert.equal(savedViews.views.length,2);
await run("hiddenRows={};range='rolling';brand='';applyTableView()");
assert.equal(run("rowHidden('version','a')"),true);
assert.equal(run('range'),'annual');
assert.equal(run('brand'),'享界');
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),30);
run("state.generation_view.mode='summary'");
await assert.doesNotReject(()=>run('applyTableView()'),'Saved views remain usable after unifying the generation hierarchy.');
assert.equal(run('range'),'annual');assert.equal(run('brand'),'享界');
await run("state.generation_view.mode='detail';hiddenRows={};viewsRestored=false;restoreInitialView()");
assert.equal(run("rowHidden('version','a')"),true);
await run('hiddenRows={};refreshHiddenRows();viewsRestored=false;restoreInitialView()');
assert.equal(run("rowHidden('version','a')"),false,'An explicitly empty working view must override an older named hiding snapshot');
assert.equal(run('range'),'annual','Working visibility must not discard saved view filters');
await run('applyTableView()');
assert.equal(run("rowHidden('version','a')"),true,'Explicitly applying the named view must restore its unchanged snapshot');
assert.equal(workingHidden()['["detail","version","a"]'],'S9 Max');
// A view updated in another browser supersedes the working hiding for its old snapshot.
savedViews.views.find(view=>view.id===savedViews.active).config.hidden={'["detail","version","b"]':'S9 Ultra'};
await run('hiddenRows={};viewsRestored=false;restoreInitialView()');
assert.equal(run("rowHidden('version','a')"),false);
assert.equal(run("rowHidden('version','b')"),true);
// Whole-model edits include hidden versions without affecting another year.
run("state={...initial,products:[...initial.products,{...initial.products[0],id:'hidden',version:'Lite'}],plans:[...initial.plans,{product_id:'hidden',month:'2026-10',sop:5,revision:2}]};gridDraft=null;hiddenRows={};brand='';model='';query='';hideRow('version','hidden','Lite');indexData();bulkPlan()");
run("gridChangeModel('享界|S9 2025款','model','不应生效 2025款');gridEditModel('享界|S9 2025款')");
assert.deepEqual(plain(run('gridPayload().catalog_changes')),[]);
assert.match(nodes.get('#app').innerHTML,/data-grid-group="享界[|]S9 2025款" data-grid-group-field="model"/);
assert.doesNotMatch(nodes.get('#app').innerHTML,/data-grid-group="享界[|]S9 2026款"/);
run("gridChangeModel('享界|S9 2025款','model','S9 改名 2025款');gridRow(gridDraft.modelRows.get('享界|S9 2025款')).values['2026-10']='60'");
payload=plain(run('gridPayload()'));
assert.deepEqual(payload.catalog_changes.map(c=>c.id).sort(),['a','hidden']);
assert.deepEqual(payload.model_groups.map(group=>group.sort()),[['a','hidden']]);
assert.ok(payload.catalog_changes.every(c=>c.model==='S9 改名 2025款'));
assert.equal(payload.entries[0].plans[0].sop,60);
run("gridAddRow('享界','S9 2025款','享界|S9 2025款');const extra=[...gridDraft.rows.values()].find(r=>r.isNew&&!r.virtual);extra.version='新增';extra.values['2026-10']='8'");
assert.match(nodes.get('#app').innerHTML,/data-grid-remove-model/);
run("gridRemoveRow(gridDraft.modelRows.get('享界|S9 2025款'))");
payload=plain(run('gridPayload()'));
assert.ok(payload.catalog_changes.every(c=>c.active!==false),'The model row cannot deactivate the model or any of its versions');
assert.equal(payload.entries.length,2);
assert.ok(payload.entries.every(c=>c.model==='S9 改名 2025款'),'New versions use the edited model name');
run("toggleModel('享界|S9 2025款')");
assert.equal(plain(run('gridPayload()')).entries.find(c=>c.plan_level==='model').plans[0].sop,60);
run("gridChangeModel('享界|S9 2025款','model','S9 2024款')");
assert.throws(()=>run('gridPayload()'),/保留年款/);
run("access.canManageModels=false;state=initial;gridDraft=null;indexData();bulkPlan();gridRender()");
run("gridEditModel('享界|S9 2025款')");
assert.doesNotMatch(nodes.get('#app').innerHTML,/data-grid-edit-model|data-grid-remove-model|data-grid-group-field/);
run("gridChangeModel('享界|S9 2025款','model','S9 改名 2025款');gridRemoveRow('a')");
assert.deepEqual(plain(run('gridPayload().catalog_changes')),[]);
run("state={...initial,products:[],plans:[]};gridDraft=null;hiddenRows={};brand='';model='';query='';range='rolling';indexData();planning();bulkPlan();gridAddRow();");
assert.equal(run('gridDraft.rows.size'),1,'An empty catalog must allow adding the first row without a workbook');
assert.match(nodes.get('#app').innerHTML,/data-new-row=/);
assert.equal(requests.some(r=>r.path.startsWith('/api/plan-workbook/')),false);
run(`
  gridDraft=null;brand='';model='';query='';hiddenRows={};access.canManageModels=false;
  state={...initial,products:[...initial.products,
    {...initial.products[0],id:'prefix',model:'2026款 M9'},
    {...initial.products[0],id:'other',version:'Pro'}]};
  indexData();bulkPlan();gridRow('a').values['2026-10']='110';
`);
assert.equal(run('gridPayload().changes[0].sop'),110,'An unrelated year-first model must not block edits');
run(`
  gridDraft=null;query='Max';model='S9 2025款';bulkPlan();
  gridRow(gridDraft.modelRows.get('享界|S9 2025款')).values['2026-10']='600';
`);
assert.equal(run("displayedSop(products(),'2026-10',true,gridMonthDrafts(['2026-10'],[]).get('2026-10')).value"),10);
assert.equal(run('gridPayload().entries[0].plans[0].sop'),600);
// A paused service still lets readers apply templates locally, without issuing a write.
run(`
  gridDraft=null;access.canWrite=false;
  tableViews={active:'',views:[{id:'shared',name:'跨月',owner:'other',owned:false,
    config:{...viewConfig(),query:'',brand:'享界',model:'',showLocks:false}}]};
`);
const beforeReadOnly=requests.length;
await run("applyTableView('shared')");
assert.equal(run('brand'),'享界');
assert.equal(run('showLocks'),false);
assert.equal(requests.length,beforeReadOnly);
const readOnlyViews=run('viewControls()');
assert.match(readOnlyViews,/跨月 · other/);
assert.doesNotMatch(readOnlyViews,/id="saved-table-view"[^>]*disabled/);
assert.match(readOnlyViews,/data-action="view-delete"[^>]*disabled/);
assert.match(readOnlyViews,/data-action="view-save"[^>]*disabled/);
console.log('PASS: direct webpage maintenance without Excel, empty-catalog row creation, inline edits, atomic payloads, uncertain retry, readonly rows, persistent hiding and saved views.');
