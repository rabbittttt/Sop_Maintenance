import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../web/operation-log.js', import.meta.url), 'utf8');
const elements = new Map();
const requests = [];
function node(id) {
  const element = {isConnected:true, dataset:{}, value:'', updates:0,
    get innerHTML() { return this.markup || ''; },
    set innerHTML(html) { this.markup=html; this.updates++; }, setAttribute(key, value) { this[key]=value; }};
  elements.set(id, element);
  return element;
}
const app = node('#app');
Object.defineProperty(app, 'innerHTML', {set() {
  node('#operation-log-filter');
  node('#operation-log-results');
}});
const context = vm.createContext({
  page:'operation-log', document:{hidden:false}, pageHeading:()=>'',
  access:{canWrite:true,user:'张三'}, committeeLevels:['普通保存','一级计委','二级计委','三级计委'],
  committeeLevelLabel:(level,brand='')=>Number(level)===3&&brand?`${brand}三级计委`:(['普通保存','一级计委','二级计委','三级计委'][Number(level)]||'计委'),
  opt:(id, label)=>`<option value="${id}">${label}</option>`,
  URLSearchParams, dateText:v=>v, esc:v=>String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;'),
  $:selector=>elements.get(selector) ?? (selector === '#operation-log-filter' ? null : node(selector)),
  api:path=>new Promise((resolve,reject)=>requests.push({path,resolve,reject}))
});
vm.runInContext(source, context);
const fixture = {recorded_at:'2026-10-22 20:00:00',owner:'张三',action:'修改计划',subject:'智界 R7',month:'2026-12',detail:'SOP计划量 100 → 0',reason:'<test>'};
const renderTable = vm.runInContext('operationLogTable', context);
const ordinary = {...fixture, plan_event:25, correction_event:25};
assert.doesNotMatch(renderTable([ordinary]), /correct-record|修改 \/ 作废/);
assert.match(renderTable([ordinary]), /data-action="committee-backfill" data-event="25">补标计委/);
assert.doesNotMatch(renderTable([fixture]), /补标计委/);
context.access.canWrite=false;
assert.doesNotMatch(renderTable([ordinary]), /补标计委/);
const tagged = {...fixture, decision:{id:6,level:3,period:'2026-10',meeting_no:2,brand:'智界'}};
assert.match(renderTable([tagged]), /data-operation-decision="6">智界三级计委 · 2026-10 第2次/);
const legacyTagged = {...fixture, decision:{id:7,level:3,period:'2026-10',meeting_no:2,brand:''}};
assert.match(renderTable([legacyTagged]), /data-operation-decision="7">三级计委 · 2026-10 第2次/);
context.access.canWrite=true;
assert.doesNotMatch(renderTable([tagged]), /补标计委|correct-record|修改 \/ 作废/);
assert.match(renderTable([{...fixture,correction_status:'已作废'}]), /<small>已作废<\/small>/);
const second = {...fixture, month:'2027-01', detail:'预测销量 — → 80'};
const grouped = renderTable([{...fixture, changes:[fixture, second]}, fixture]);
assert.equal(grouped.match(/<tbody>(.*?)<\/tbody>/s)[1].match(/<tr>/g).length, 2);
assert.equal(grouped.match(/智界 R7/g).length, 2);
assert.equal(grouped.match(/&lt;test>/g).length, 2);
assert.match(grouped, /<li><strong>2026-12<\/strong> SOP计划量 100 → 0<\/li>/);
assert.match(grouped, /<li><strong>2027-01<\/strong> 预测销量 — → 80<\/li>/);
const mixed = renderTable([{...fixture, changes:[fixture,
  {...second, action:'新增计划', subject:'智界 <S7>', reason:'新车型'}]}]);
assert.match(mixed, /批量维护/);
assert.match(mixed, /2 个对象/);
assert.match(mixed, /新增计划 · 智界 &lt;S7> · 2027-01<\/strong> 预测销量 — → 80.*新车型/);
const results = ()=>elements.get('#operation-log-results').innerHTML;
const open = vm.runInContext('operationLogPage', context);
let pending = open();
assert.equal(requests.at(-1).path, '/api/operations');
requests.at(-1).resolve({items:[fixture],remaining_pages:2,next_cursor:'log+/1='});
await pending;
for (const value of ['张三','智界 R7','2026-12','100 → 0','&lt;test>','上一页','下一页']) assert.ok(results().includes(value),value);
const pageLabel=()=>elements.get('#operation-log-page-count').textContent;
assert.equal(pageLabel(),'第 1 页 / 共 2 页');
assert.equal(elements.get('#operation-log-results')['aria-busy'],'false');
const poll = vm.runInContext('pollOperationLog', context);
const body = elements.get('#operation-log-results');
const initialWrites = body.updates;
let checks = requests.length;
context.document.hidden=true;
await poll();
assert.equal(requests.length,checks);
context.document.hidden=false;
pending=poll();
await poll();
assert.equal(requests.length,checks+1);
requests.at(-1).resolve({items:[fixture],remaining_pages:2,next_cursor:'log+/1='});
await pending;
assert.equal(body.updates,initialWrites,'Unchanged polling keeps the table DOM intact');
pending=poll();
requests.at(-1).reject(new Error('暂时离线'));
await pending;
assert.equal(body.updates,initialWrites);
pending=poll();
requests.at(-1).resolve({items:[{...fixture,owner:'李四'}],remaining_pages:2,next_cursor:'log+/1='});
await pending;
assert.match(results(),/李四/);

pending = elements.get('#operation-log-next').onclick();
assert.equal(requests.at(-1).path,'/api/operations?cursor=log%2B%2F1%3D');
requests.at(-1).resolve({items:[{...fixture,subject:'享界 S9'}],remaining_pages:1,next_cursor:null});
await pending;
assert.equal(pageLabel(),'第 2 页 / 共 2 页');
checks=requests.length;
await poll();
assert.equal(requests.length,checks);
assert.match(results(), /id="operation-log-next" disabled/);
pending = elements.get('#operation-log-prev').onclick();
assert.equal(requests.at(-1).path, '/api/operations');
const previous = requests.at(-1);
const filter = elements.get('#operation-log-filter');
filter.value = 'reconcile';
const changed = filter.onchange();
assert.equal(requests.at(-1).path, '/api/operations?entity=reconcile');
requests.at(-1).resolve({items:[],remaining_pages:0,next_cursor:null});
await changed;
previous.resolve({items:[fixture],remaining_pages:1,next_cursor:null});
await pending;
assert.equal(pageLabel(),'共 0 页');
assert.match(results(), /暂无操作记录/);
assert.doesNotMatch(results(), /张三|上一页/);

pending = open();
requests.at(-1).reject(new Error('请求失败'));
await pending;
assert.match(results(), /请求失败/);
pending = elements.get('#operation-log-retry').onclick();
assert.equal(requests.at(-1).path, '/api/operations?entity=reconcile');
context.page = 'history';
elements.get('#operation-log-results').innerHTML = '其他页面';
requests.at(-1).resolve({items:[fixture],remaining_pages:1,next_cursor:null});
await pending;
assert.equal(results(),'其他页面');
console.log('PASS: operation log shows owner, changes and reasons; filters, cursor pagination, stale responses, retry and navigation.');
