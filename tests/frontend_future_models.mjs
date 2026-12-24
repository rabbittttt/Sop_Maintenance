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
assert.match(nodes.get('#page-tools').innerHTML,/data-action="manage-products"/);
for(const admin of [false,true]){
  context.admin=admin;
  run('access.canManageModels=admin;gridDraft=null;bulkPlan()');
  assert.doesNotMatch(html(),/data-action="grid-add"|data-grid-add-brand|data-grid-remove-model|data-grid-choose-model/);
  assert.match(html(),/data-grid-month=/);
  run('gridDraft=null');
}

const model={brand:'享界',model:'新车型 2028款'};
context.modelInput=model;
const items=(versions,newModel=true)=>{
  context.names=versions;
  context.newModel=newModel;
  return plain(run('catalogNewItems(modelInput,names,newModel)'));
};
const only=items(['','  ']);
assert.equal(only.length,1);
assert.equal(only[0].plan_level,'model');
const multi=items(['Max','  ','纯电 Pro','增程 Pro']);
assert.equal(multi.length,4);
assert.deepEqual(multi.slice(1).map(p=>p.version),['Max','纯电 Pro','增程 Pro']);
assert.ok(multi.every(p=>p.model===model.model&&p.brand===model.brand));
assert.throws(()=>items(['Max',' 2028款 · MAX ']),/重复/);
assert.throws(()=>items([' '],false),/版本名称/);
context.modelInput={brand:'享界',model:'已有车型 2026款'};
assert.throws(()=>items([]),/车型年款已存在/);
assert.throws(()=>items(['Max'],false),/已存在/);
assert.deepEqual(items(['Lite','Ultra'],false).map(p=>p.version),['Lite','Ultra']);
context.modelInput={...model,model:'新车型'};
assert.throws(()=>items([]),/带年款/);

context.multi=multi;
result={ok:true,created_count:4};
run('refreshCatalog=async()=>{}');
await run("createCatalogModel(multi,'测试')");
assert.equal(requests.length,1);
const {path,body}=requests[0];
assert.equal(path,'/api/plans/batch-edit');
assert.equal(body.generation_mode,'summary');
assert.equal(body.generation_rule_signature,'rule');
assert.equal(body.entries.length,4);
assert.equal(new Set(body.entries.map(p=>p.client_id)).size,4);
assert.ok(body.entries.every(p=>p.plans.length===0));
assert.equal(body.entries[0].plan_level,'model');
console.log('PASS: catalog-only model creation, optional version list, duplicate handling and atomic submission.');
