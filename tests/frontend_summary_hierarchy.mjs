import assert from 'node:assert/strict';
import {randomUUID,randomFillSync} from 'node:crypto';
import vm from 'node:vm';

import {dashboardSource as source} from './dashboard_source.mjs';
const month='2026-10',summary='智界 R7 2026款汇总';
const totalLabel='车型总量（不分版本）';
const parent={id:'summary-total',brand:'智界',model:'R7 2026款',catalog_model:'R7 2026款',version:totalLabel,
  plan_level:'model',summary_generation:summary,summary_member_product_ids:['member-total','a1','a2','b1'],active:true,revision:3};
const derived={id:'summary-version',brand:'智界',model:'R7 2026款',version:'Max',generation:summary,
  source_generations:[summary],summary_generation:summary,member_product_ids:['a1','b1'],read_only:true,active:true,revision:0};
const standalone={id:'standalone',brand:'享界',model:'S9 2026款',version:'Max',generation:'享界 S9 2026款',active:true,revision:1};
const members=[
  {id:'member-total',brand:'智界',model:'R7 2026款',catalog_model:'R7',version:totalLabel,plan_level:'model',
    generation:'智界 R7 2026款',parent_generation:summary,active:true,revision:4},
  {id:'a1',brand:'智界',model:'R7 2026款',catalog_model:'R7',version:'Max',generation:'智界 R7 2026款',parent_generation:summary,active:true,revision:2},
  {id:'a2',brand:'智界',model:'R7 2026款',catalog_model:'R7',version:'Pro',generation:'智界 R7 2026款',parent_generation:summary,active:true,revision:2},
  {id:'b1',brand:'智界',model:'R7 2025款',catalog_model:'R7',version:'Max',generation:'智界 R7 2025款',parent_generation:summary,active:true,revision:2},
];
const initial={current_month:month,plan_end:'2027-12',months:[month],now:'2026-10-29T12:00:00+08:00',meta:{},
  settings:{generation_mode:'summary'},generation_view:{mode:'summary',hierarchy:true,rule_signature:'live-rule'},
  products:[parent,derived,standalone],
  plans:[{product_id:parent.id,month,sop:null,auto_sop:80,auto_partial:false,revision:2},
    {product_id:derived.id,month,sop:40,read_only:true,revision:0},{product_id:standalone.id,month,sop:30,revision:1}],
  sales:[{product_id:derived.id,month,metric:'locked_orders',value:6}],
  model_sales:[{generation:summary,month,metric:'locked_orders',value:1000}],receipts:[],
  generation_members:{products:members,
    plans:[{product_id:'member-total',month,sop:50,revision:5},{product_id:'a1',month,sop:10,revision:6},
      {product_id:'a2',month,sop:20,revision:7},{product_id:'b1',month,sop:30,revision:8}],
    sales:[{product_id:'a1',month,metric:'locked_orders',value:1},{product_id:'a2',month,metric:'locked_orders',value:2},
      {product_id:'b1',month,metric:'locked_orders',value:3}],
    model_sales:[{generation:'智界 R7 2026款',month,metric:'locked_orders',value:600},
      {generation:'智界 R7 2025款',month,metric:'locked_orders',value:400}],
    groups:[{summary_generation:summary,parent_product_id:parent.id,member_product_ids:members.map(p=>p.id),brand:parent.brand,model:parent.model}]},
  workbook_sync:{status:'absent'}};
const nodes=new Map(),storage=new Map(),toasts=[];
const element=()=>({innerHTML:'',textContent:'',value:'',disabled:false,inert:false,focus(){},setAttribute(){},removeAttribute(){}});
for(const selector of ['#app','#plan-options','#grid-error','#table-view-name','#current-time','#owner-btn','#page-title'])nodes.set(selector,element());
const context=vm.createContext({initial:structuredClone(initial),
  document:{querySelector:s=>nodes.get(s)||null,querySelectorAll:()=>[]},
  localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)},
  crypto:{randomUUID,getRandomValues:a=>randomFillSync(a)},clearTimeout(){},setTimeout(callback){callback();},
  notify:(text,error)=>toasts.push({text,error})});
vm.runInContext(source.split("document.addEventListener('click'")[0],context);
const run=code=>vm.runInContext(code,context),plain=value=>JSON.parse(JSON.stringify(value));
run("let searchTimer;state=initial;owner='测试';metric='locked_orders';toast=notify;indexData();planning()");
const app=nodes.get('#app');

// Root totals contain only summaries and independent models. Members are lookup-only.
assert.equal(run('state.products.length'),3);
assert.equal(run('allProducts().length'),7);
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),110,'The parent uses member model totals, without adding members again.');
assert.equal(run("sumPlan(allProducts().filter(p=>p.parent_generation),'2026-10','sop').value"),80);
assert.equal(run("sumSales(state.products.filter(p=>p.brand==='智界'),'2026-10',salesIndex,true).value"),1000);
assert.equal(run("sumSales(allProducts().filter(p=>p.model==='R7 2026款'&&p.parent_generation),'2026-10',salesIndex,true).value"),600,
  'Expanded member models retain their original vehicle lock rows.');
assert.doesNotMatch(app.innerHTML,/id="generation-filter"|仅单代际|仅汇总代际/);
assert.doesNotMatch(app.innerHTML,/data-version="a1"|R7 2025款/,'Members start collapsed.');

// A member can have the same display label as its parent; their keys must differ.
context.parent=parent;context.member=members[1];
const parentKey=run('modelGroupKey(parent)'),memberKey=run('modelGroupKey(member)');
assert.notEqual(parentKey,memberKey);
context.parentKey=parentKey;context.memberKey=memberKey;

// The two toolbar actions control separate levels of the same hierarchy.
await run("handleAction('expand-versions',{})");
assert.match(app.innerHTML,/data-version="standalone"/);
assert.doesNotMatch(app.innerHTML,/R7 2025款|data-version="a1"/);
await run("handleAction('expand-generations',{})");
assert.match(app.innerHTML,/R7 2025款/);
assert.match(app.innerHTML,/data-version="a1"/);
run('toggleModel(memberKey)');
assert.doesNotMatch(app.innerHTML,/data-version="a1"/);
assert.match(app.innerHTML,/data-version="standalone"/);
assert.match(app.innerHTML,/data-version="b1"/);
await run("handleAction('expand-versions',{})");
assert.match(app.innerHTML,/R7 2025款/);
assert.doesNotMatch(app.innerHTML,/data-version="(standalone|a1|b1)"/);
run("tableViews={active:'split',views:[{id:'split',name:'仅展开合并代际',config:viewConfig()}]};selectedView='split'");
await run("handleAction('expand-generations',{})");
assert.doesNotMatch(app.innerHTML,/R7 2025款/);
run("applyLoadedView('split');planning()");
assert.match(app.innerHTML,/R7 2025款/);
assert.doesNotMatch(app.innerHTML,/data-version="a1"/);
run("const {bulkExpansion:ignoredBulk,rowExpansion:ignoredRows,...legacyExpansionView}=viewConfig();legacyExpansionView.allExpanded=true;legacyExpansionView.expanded=[];tableViews.views.push({id:'legacy-expanded',name:'旧展开视图',config:legacyExpansionView});applyLoadedView('legacy-expanded');planning()");
assert.match(app.innerHTML,/data-version="a1"/);
assert.match(app.innerHTML,/data-version="standalone"/);
assert.match(run('viewControls()'),/<option value="legacy-expanded" selected/);
run("bulkExpansion={versions:null,generations:null};rowExpansion.clear();tableViews={active:'',views:[]};selectedView='';planning()");

run('toggleModel(parentKey)');
assert.match(app.innerHTML,/R7 2025款/);
assert.doesNotMatch(app.innerHTML,/data-version="a1"/,'Expanding the summary reveals members before versions.');
run('toggleModel(memberKey)');
assert.match(app.innerHTML,/data-version="a1"/);assert.match(app.innerHTML,/data-version="a2"/);
const versionRows=[...app.innerHTML.matchAll(/<tr\b[^>]*data-plan-metric="(locks|sop)"[^>]*data-version="(a1|a2)"/g)].map(m=>[m[1],m[2]]);
assert.deepEqual(versionRows,[['locks','a1'],['locks','a2'],['sop','a1'],['sop','a2']],
  'Expanded versions keep lock rows before plan rows.');
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),110);

// Each previous committee level has its own control and full-year total.
const legacyVisibility=vm.createContext({localStorage:{getItem:key=>key==='sop-show-committee'?'false':null}});
vm.runInContext(source.split("document.addEventListener('click'")[0],legacyVisibility);
assert.deepEqual(plain(vm.runInContext('showCommitteeLevels',legacyVisibility)),[false,false,false]);
const newerVisibility=vm.createContext({localStorage:{getItem:key=>key==='sop-show-committee'?'false':key==='sop-show-committee-levels'?'[true,false,true]':null}});
vm.runInContext(source.split("document.addEventListener('click'")[0],newerVisibility);
assert.deepEqual(plain(vm.runInContext('showCommitteeLevels',newerVisibility)),[true,false,true],'The three new choices override the old preference.');
run(`state.committee={amounts:[
  {level:1,model_key:parentKey,month:'2026-01',sop:100},
  {level:1,model_key:parentKey,month:'2026-10',sop:0},
  {level:1,model_key:parentKey,month:'2026-12',sop:20},
  {level:1,model_key:memberKey,month:'2026-12',sop:900},
  {level:1,model_key:'享界|S9  2026款',current_model_key:'享界|S9 2026款',month:'2026-12',sop:30},
  {level:2,model_key:parentKey,month:'2026-11',sop:5},
  {level:3,model_key:parentKey,month:'2026-10',sop:0}
]};indexData();planning()`);
const committeeRow=level=>app.innerHTML.match(new RegExp(`<tr class="committee-row" data-committee-level="${level}" data-committee-model="[^\"]+"[^]*?<\\/tr>`))?.[0];
assert.deepEqual(plain(run('showCommitteeLevels')),[false,false,false]);
const rollup=(level,brand='')=>{
  const scope=brand?'data-committee-brand="'+brand+'"':'data-committee-total';
  return [...app.innerHTML.matchAll(/<tr class="committee-row [^"]+"[^]*?<\/tr>/g)]
    .find(([row])=>row.includes('data-committee-level="'+level+'"')&&row.includes(scope))?.[0];
};
assert.doesNotMatch(app.innerHTML,/class="committee-row/);
for(const level of [1,2,3])await run("handleAction('toggle-committee',{dataset:{committeeLevel:"+level+"}})");
assert.deepEqual(plain(run('showCommitteeLevels')),[true,true,true]);
assert.match(nodes.get('#plan-options').innerHTML,/品牌显示[^]*?明细层级[^]*?指标显示[^]*?上期计委[^]*?到品牌[^]*?data-committee-level="1"[^]*?data-committee-level="2"[^]*?data-committee-level="3"[^]*?到车型[^]*?到版本/);
assert.match(app.innerHTML,/rowspan="5"/);
// The parent has a total and a derived version. Its expanded child also has a decision.
assert.match(rollup(1,'智界'),/>20<\/td><td [^>]*data-plan-year="2026">120<\/td>/);
assert.match(rollup(1,'享界'),/>30<\/td><td [^>]*data-plan-year="2026">30<\/td>/);
assert.match(rollup(1),/>50<\/td><td [^>]*data-plan-year="2026">150<\/td>/);
assert.match(rollup(2),/data-plan-year="2026">5<\/td>/);
assert.match(rollup(3,'享界'),/data-plan-year="2026"><\/td>/);
assert.match(rollup(3),/data-plan-year="2026">0<\/td>/);
run("brand='享界';planning()");
assert.equal(rollup(1),undefined,'Brand detail does not inherit overview committee selections.');
await run("handleAction('toggle-committee',{dataset:{committeeLevel:'1',committeeScope:'brand'}})");
assert.equal(rollup(1,'智界'),undefined);
assert.match(rollup(1),/data-plan-year="2026">30<\/td>/);
run("brand='';planning()");
assert.match(committeeRow(1),/data-plan-year="2026">120<\/td>/,'The rolling annual column includes January outside the visible M+6 window.');
assert.match(committeeRow(3),/data-plan-year="2026">0<\/td>/,'Explicit zero stays visible.');
const levelTwoCells=[...committeeRow(2).matchAll(/<td\b[^>]*>[^]*?<\/td>/g)].map(match=>match[0]);
assert.match(levelTwoCells[5],/^<td class="number"><\/td>$/,'Undecided October stays blank.');
assert.match(levelTwoCells[6],/>5<\/td>$/,'November keeps its partial decision.');
await run("handleAction('toggle-committee',{dataset:{committeeLevel:'2'}})");
assert.deepEqual(plain(run('showCommitteeLevels')),[true,false,true]);
assert.equal(committeeRow(2),undefined);
assert.equal(rollup(2,'智界'),undefined);
assert.equal(rollup(2),undefined);
assert.match(app.innerHTML,/rowspan="4"/);
assert.equal(storage.get('sop-show-committee-levels'),'[true,false,true]');
run("range='annual';planYear='2026';planning()");
assert.match(rollup(1),/data-plan-year="2026">150<\/td><\/tr>$/);
assert.match(committeeRow(1),/data-plan-year="2026">120<\/td>/,'The annual view keeps the same full-year committee amount.');
assert.match(committeeRow(3),/data-plan-year="2026">0<\/td>/);
run("planYear='2027';planning()");
assert.match(rollup(1),/data-plan-year="2027"><\/td><\/tr>$/);
assert.match(committeeRow(1),/data-plan-year="2027"><\/td><\/tr>$/,'A year with no prior decision remains blank.');
run("range='rolling';bulkPlan();gridRow('summary-total').values['2026-10']='120'");
for(const admin of [false,true]){
  context.testAdmin=admin;
  run('access.canManageModels=testAdmin;gridRender()');
  assert.doesNotMatch(app.innerHTML,/data-grid-edit-model|data-grid-group-field|data-grid-choose-model|data-grid-remove-model/);
  assert.match(app.innerHTML,/data-expand/);
}
await run("handleAction('toggle-committee',{dataset:{committeeLevel:'3'}})");
assert.equal(run("gridRow('summary-total').values['2026-10']"),'120','Changing a level while editing must preserve the draft.');
run('gridDraft=null');
const currentView=plain(run('viewConfig()'));
context.currentView=currentView;
run("tableViews={active:'committee-view',views:[{id:'committee-view',name:'计委视图',config:currentView}]};selectedView='committee-view';planning()");
assert.match(run('viewControls()'),/<option value="committee-view" selected/);
run("restoreViewConfig({...currentView,showCommitteeLevels:undefined,showCommittee:false})");
assert.deepEqual(plain(run('showCommitteeLevels')),[false,false,false],'An old saved view with the single switch off hides all three levels.');
run("restoreViewConfig({...currentView,showCommitteeLevels:undefined,showCommittee:true})");
assert.deepEqual(plain(run('showCommitteeLevels')),[true,true,true]);
run("tableViews={active:'committee-view',views:[{id:'committee-view',name:'计委视图',config:{...currentView,showCommitteeLevels:undefined,showCommittee:true}}]};selectedView='committee-view'");
assert.match(run('viewControls()'),/<option value="committee-view" selected/,'A legacy view stays selected after migration.');

// Explicit summary values take precedence, including zero; clearing restores member sums.
run("state.plans.find(p=>p.product_id==='summary-total').sop=120;indexData()");
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),150);
run("state.plans.find(p=>p.product_id==='summary-total').sop=0;state.plans.find(p=>p.product_id==='summary-total').auto_partial=true;indexData()");
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),30);
assert.equal(run("sumPlan([parent],'2026-10','sop').partial||false"),false,'An explicit zero is complete even when member fallback is partial.');
run("state.plans.find(p=>p.product_id==='summary-total').sop=null;state.plans.find(p=>p.product_id==='summary-total').auto_partial=false;indexData()");
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),110);

// Export keeps parent/child row identity separate, and editable cells contain raw inputs.
const exportWithDetails=plain(run("buildPlanExport({includeLocks:true,includeVersions:true,selectedMonths:['2026-10']})"));
assert.deepEqual([...exportWithDetails.selectedProductIds].sort(),['summary-total','standalone','member-total','a1','a2','b1'].sort());
assert(!exportWithDetails.selectedProductIds.includes('summary-version'),'Derived aggregate versions are not maintenance inputs.');
assert.equal(exportWithDetails.rowParentGenerations.length,exportWithDetails.rows.length);
const valueColumn=exportWithDetails.headers.indexOf(month);
const parentEffectiveIndex=exportWithDetails.rows.findIndex((row,index)=>row[0]==='车型汇总'&&row[1]==='智界'&&row[2]==='R7 2026款'&&row[4]==='SOP计划量'&&!exportWithDetails.rowParentGenerations[index]);
const parentLockIndex=exportWithDetails.rows.findIndex((row,index)=>row[0]==='车型汇总'&&row[1]==='智界'&&row[2]==='R7 2026款'&&row[4]==='锁单数'&&!exportWithDetails.rowParentGenerations[index]);
const childLockIndex=exportWithDetails.rows.findIndex((row,index)=>row[0]==='车型汇总'&&row[2]==='R7 2026款'&&row[4]==='锁单数'&&exportWithDetails.rowParentGenerations[index]===summary);
assert(parentEffectiveIndex>=0&&parentLockIndex>=0&&childLockIndex>=0);
assert.equal(exportWithDetails.rows[parentEffectiveIndex][valueColumn],80);
assert.equal(exportWithDetails.rows[parentLockIndex][valueColumn],1000,'Including maintenance details cannot drop the parent vehicle lock quantity.');
assert.equal(exportWithDetails.rows[childLockIndex][valueColumn],600);
const parentInputIndex=exportWithDetails.rowProductIds.findIndex((id,index)=>id==='summary-total'&&exportWithDetails.rows[index][4]==='SOP计划量');
const memberInputIndex=exportWithDetails.rowProductIds.findIndex((id,index)=>id==='member-total'&&exportWithDetails.rows[index][4]==='SOP计划量');
assert(parentInputIndex>=0&&memberInputIndex>=0);
assert.equal(exportWithDetails.rows[parentInputIndex][valueColumn],null,'The editable parent total must remain blank when only fallback is known.');
assert.equal(exportWithDetails.rowParentGenerations[parentInputIndex],null);
assert.equal(exportWithDetails.rows[memberInputIndex][valueColumn],50);
assert.equal(exportWithDetails.rowParentGenerations[memberInputIndex],summary);
const rootOnlyExport=plain(run("buildPlanExport({includeLocks:true,includeVersions:false,selectedMonths:['2026-10']})"));
assert(rootOnlyExport.selectedProductIds.every(id=>initial.products.some(p=>p.id===id)));
assert(rootOnlyExport.rowParentGenerations.every(value=>value==null));
assert(rootOnlyExport.rows.every(row=>row[0]==='车型汇总'));
assert.equal(run("exportScope({allProducts:true})"),'全部品牌 · 全部车型（不含问界、尚界）');
const independentExport=plain(run("buildPlanExport({includeLocks:false,includeVersions:true,selectedMonths:['2026-10']},state.products.filter(p=>p.brand==='享界'))"));
assert.deepEqual(independentExport.selectedProductIds,['standalone'],'A filtered parent scope must not pull unrelated members into the workbook.');

// Merely opening maintenance must never save an automatic value as a manual override.
run('bulkPlan()');
assert.equal(run("gridRow('summary-total').baselines['2026-10'].sop"),null);
let payload=plain(run('gridPayload()'));
assert.equal(payload.changes.length,0);assert.equal(payload.entries.length,0);assert.equal(payload.catalog_changes.length,0);
run("gridRow('summary-total').values['2026-10']='120'");
payload=plain(run('gridPayload()'));
assert.deepEqual(payload.changes,[{product_id:'summary-total',month,sop:120,revision:2}]);
assert.equal(payload.entries.length,0);assert.equal(payload.catalog_changes.length,0);
run("gridDraft=null;bulkPlan();gridRow('a1').values['2026-10']='15'");
payload=plain(run('gridPayload()'));
assert.deepEqual(payload.changes,[{product_id:'a1',month,sop:15,revision:6}]);assert.equal(payload.catalog_changes.length,0);
const liveSop=()=>run(`displayedSop(products(),'2026-10',true,gridMonthDrafts().get('2026-10')).value`);
assert.equal(liveSop(),110,'Member override still takes precedence over a version edit');
run("gridRow('member-total').values['2026-10']=''");
assert.equal(liveSop(),95,'The edited versions roll into the member, summary and total once');
run("gridRow('summary-total').values['2026-10']='200'");
assert.equal(liveSop(),230,'A manual summary overrides all members');
run("gridRow('summary-total').values['2026-10']=''");
assert.equal(liveSop(),95);
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),110);
run('gridDraft=null');

// Direct summary maintenance works even without any member products or plans.
const savedMembers=run('state.generation_members');context.savedMembers=savedMembers;
run("state.generation_members={products:[],plans:[],sales:[],model_sales:[],groups:[]};state.plans.find(p=>p.product_id==='summary-total').auto_sop=null;indexData();bulkPlan();gridRow('summary-total').values['2026-10']='321'");
assert.equal(run("sumPlan([parent],'2026-10','sop').total"),1,'A summary without member plans is still an applicable editable plan.');
payload=plain(run('gridPayload()'));
assert.deepEqual(payload.changes,[{product_id:'summary-total',month,sop:321,revision:2}]);
run("gridDraft=null;state.generation_members=savedMembers;state.plans.find(p=>p.product_id==='summary-total').auto_sop=80;indexData();planning()");

// Hiding members changes presentation only, never the parent or brand aggregate.
run("hideRow('model',memberKey,'R7 2026款')");
assert.equal(run("rowHidden('model',parentKey)"),false);
assert.equal(run("rowHidden('model',memberKey)"),true);
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),110);

// Confirmed member actuals and unconfirmed members' plans share the historical SOP cells.
run(`state.receipt_actuals=[{model_key:memberKey,month:'2026-09',quantity:0,status:'corrected',revision:12}];
  state.version_receipt_actuals=[{product_id:'a1',month:'2022-12',quantity:4,status:'settled',revision:2}];
  state.generation_members.plans.push({product_id:'b1',month:'2026-09',sop:14,revision:1});
  indexData()`);
assert.equal(run("displayedSop([parent],'2026-09').value"),14);
assert.ok(!run("displayedSop([parent],'2026-09').isReceipt"),'A member plan mixed with an actual is still a plan');
assert.match(run("planRow(allProducts().filter(p=>modelGroupKey(p)===memberKey),'R7','model',memberKey,['2026-09'])"),
  /sop-cell number past-month receipt-actual"[^>]*>0<\/td>/,'Corrected zero is a confirmed receipt');
assert.ok(run("planMonths().includes('2022-12')"),'A historical receipt can be the only record in its year');
assert.equal(run("displayedSop([parent],'2022-12').value"),4);
assert.equal(run("displayedSop([parent],'2022-12').isReceipt"),true,'Version actuals propagate through member and parent totals');
run("state.receipt_actuals.push({model_key:parentKey,month:'2026-09',quantity:6,status:'settled',revision:13});indexData()");
assert.equal(run("displayedSop(products(),'2026-09').value"),6);
assert.match(run("planMonthHeaders(['2026-09'],true,'2026',products())"),/past-month receipt-actual/);
assert.doesNotMatch(run("planMonthHeaders(['2026-09'],true,'2026')"),/receipt-actual/,'Other tabs do not show SOP actuals');
assert.equal(run("displayedSop(allProducts().filter(p=>p.parent_generation),'2026-09').value"),14);

// Previously saved single-generation views remain usable after unifying the hierarchy.
context.legacyHidden=JSON.stringify(['detail','brand','智界']);
run("tableViews={active:'legacy',views:[{id:'legacy',name:'原有视图',config:{generation_mode:'detail',hidden:{[legacyHidden]:'智界'},range:'rolling',showWenjie:true,showLocks:true,expanded:[]}}]};applyLoadedView('legacy');planning()");
assert.equal(run("tableViews.active"),'legacy');
assert.equal(run("rowHidden('brand','智界')"),true);
assert.equal(run("sumPlan(products(),'2026-10','sop').value"),110);
assert(!toasts.some(t=>/请先切换代际/.test(t.text)));

// Level-3 committee labels, batch keys, and single-brand validation.
assert.equal(run("committeeLevelLabel(3,'智界')"),'智界三级计委');
assert.equal(run("committeeLevelLabel(3,'')"),'三级计委');
assert.equal(run("committeeLevelLabel(2,'智界')"),'二级计委');
assert.equal(run("committeeBatchKey({period:'2026-10',level:3,meeting_no:1,brand:'智界'})"),'2026-10|3|1|智界');
assert.equal(run("committeeBatchKey({period:'2026-10',level:2,meeting_no:1,brand:'智界'})"),'2026-10|2|1');
run("state.now='2026-10-15T12:00:00+08:00';state.committee={current_period:'2026-10',plan_months:['2026-10','2026-11'],amounts:[]}");
assert.doesNotMatch(run("committeeFields({level:3,period:'2026-10',meeting_no:1,meeting_date:'2026-10-10',scope:'brands',brands:[],model_keys:[],start_month:'2026-10',end_month:'2026-11',base_revision:'r1'})"),/value="all"/);
assert.match(run("committeeSelectionControls({level:3,period:'2026-10',scope:'brands',brands:['智界'],model_keys:[]})"),/type="radio"[^>]*value="智界" checked/);
assert.throws(()=>run("committeePayload({level:3,period:'2026-10',meeting_no:1,meeting_date:'2026-10-10',scope:'all',brands:[],model_keys:[],start_month:'2026-10',end_month:'2026-11',base_revision:'r1'})"),/三级计委/);
assert.throws(()=>run("committeePayload({level:3,period:'2026-10',meeting_no:1,meeting_date:'2026-10-10',scope:'brands',brands:['智界','享界'],model_keys:[],start_month:'2026-10',end_month:'2026-11',base_revision:'r1'})"),/三级计委/);
assert.equal(run("committeePayload({level:3,period:'2026-10',meeting_no:1,meeting_date:'2026-10-10',scope:'brands',brands:['智界'],model_keys:[],start_month:'2026-10',end_month:'2026-11',base_revision:'r1'}).brands[0]"),'智界');

// Historical receipt-pending and history-plan visual markers preserve cell text.
run(`state.receipt_actuals=[
  {model_key:memberKey,month:'2026-09',quantity:0,status:'corrected',revision:12},
  {model_key:parentKey,month:'2026-08',quantity:22,status:'pending',revision:14}
];
state.version_receipt_actuals=[{product_id:'a1',month:'2022-12',quantity:4,status:'settled',revision:2}];
state.plans.push({product_id:parent.id,month:'2026-07',sop:35,revision:1});
indexData()`);
const histRow = run("planRow([parent],'汇总','model',parentKey,['2026-07','2026-08','2026-09'])");
assert.match(histRow,/class="sop-cell number past-month history-plan" title="已过去月份，当前显示历史SOP计划（尚无入库实绩）">35<\/td>/);
assert.match(histRow,/class="sop-cell number past-month receipt-pending" title="存在待确认入库量（未结算）：22"><span class="missing">—<\/span><\/td>/);
const settledRow = run("planRow(allProducts().filter(p=>modelGroupKey(p)===memberKey),'R7','model',memberKey,['2026-09'])");
assert.match(settledRow,/class="sop-cell number past-month receipt-actual" title="已结算实际入库量">0<\/td>/);
assert.doesNotMatch(settledRow,/receipt-pending|history-plan/);
console.log('PASS: unified summary hierarchy, editable summary overrides, child expansion/locks, safe inline saves, no double counting and saved-view compatibility.');
