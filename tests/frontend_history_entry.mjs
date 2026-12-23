import assert from 'node:assert/strict';
import {entryMonthCount,importRows} from '../web/receipt-editor.mjs';

for (const tier of [1,2]) {
  assert.deepEqual(Array.from({length:12},(_,i)=>entryMonthCount('2026-'+String(i+1).padStart(2,'0'),tier)),
    [12,11,10,9,8,7,7,7,16,15,14,13]);
}
for (let m=1;m<=12;m++)assert.equal(entryMonthCount('2026-'+String(m).padStart(2,'0'),3),7);

const models = [{key:'r',brand:'智界',model:'R 2026款'}, {key:'m',brand:'智界',model:'M 2026款',parent_generation:'X'}];
const sheet = (metric, ...rows) => ({name:'补录', rows:[['品牌','车型','月份',metric,'所属汇总代际'], ...rows]});
const a = ['智界','R 2026款','2026-01-01',0,'—'];
const b = ['智界','M 2026款','2026-02',40,'X'];
const expected = [{model_key:'r',month:'2026-01',quantity:0},{model_key:'m',month:'2026-02',quantity:40}];
for (const [kind,metric] of Object.entries({receipt:'实际入库量',committee:'计委决策量'})) {
  const source=sheet(metric,a,b,['','','','']);
  assert.deepEqual(importRows([source],models,kind),expected);
  assert.throws(()=>importRows([source,sheet(metric,a)],models,kind),/重复/);
  assert.throws(()=>importRows([{...source,formulaCells:['D3']}],models,kind),/公式/);
  assert.throws(()=>importRows([sheet(metric,[...a.slice(0,3),1.2])],models,kind),/非负整数/);
  const matrix={name:metric,rows:[
    ['品牌','车型','所属汇总代际','补录类型','2026-01','2026.02','2026-03-01'],
    ['智界','R 2026款','—',metric,0,'',null],
    ['智界','M 2026款','X',metric,null,40,'']
  ]};
  assert.deepEqual(importRows([matrix],models,kind),expected);
  assert.deepEqual(importRows([sheet(metric,['智界','R 2026款','2026-01',0,'—'])],models,kind),[expected[0]]);
  assert.throws(()=>importRows([matrix,source],models,kind),/重复/);
  assert.throws(()=>importRows([matrix],models,kind==='receipt'?'committee':'receipt'),/补录类型/);
  const wide=(...months)=>({name:metric,rows:[['品牌','车型',...months],['智界','R 2026款',0,25]]});
  assert.throws(()=>importRows([wide('2026-01','2026.01')],models,kind),/重复/);
  assert.throws(()=>importRows([wide('2026-01','2026-13')],models,kind),/月份表头/);
  assert.deepEqual(importRows([wide('1月','2月')],models,kind,'2026'),[expected[0],{model_key:'r',month:'2026-02',quantity:25}]);
  const rolling=['2025-12','2026-01','2026-02'];
  assert.deepEqual(importRows([wide('12月','1月')],models,kind,rolling),[
    {model_key:'r',month:'2025-12',quantity:0},{model_key:'r',month:'2026-01',quantity:25}]);
  assert.deepEqual(importRows([sheet(metric,['智界','R 2026款','1月',0,'—'])],models,kind,rolling),[expected[0]]);
  assert.throws(()=>importRows([wide('12月','2026-01'),sheet(metric,a)],models,kind,rolling),/重复/);
  assert.throws(()=>importRows([wide('12月','1月')],models,kind,[...rolling,'2026-12']),/多个年份/);
  assert.throws(()=>importRows([wide('2025-01','2025-12')],models,kind,rolling),/超出补录范围/);
  assert.throws(()=>importRows([sheet(metric,['智界','R 2026款','2026-03',0])],models,kind,rolling),/超出补录范围/);
}
assert.equal(importRows([sheet('计委决策量',[...a.slice(0,3),74.99999999999996])],models,'committee')[0].quantity,75);
assert.throws(()=>importRows([sheet('SOP计划量',a)],models,'sop'),/仅支持补录/);
assert.throws(()=>importRows([sheet('SOP计划量',a)],models,'committee'),/表头/);
const oldPlan={name:'SOP计划量',rows:[['品牌','车型','补录类型','2026-01'],['智界','R 2026款','SOP计划量',10]]};
assert.throws(()=>importRows([oldPlan],models,'committee'),/补录类型/);
assert.throws(()=>importRows([sheet('SOP计划量',a)],models,'receipt'),/表头/);
assert.deepEqual(importRows([sheet('实际发货量',a,b)],models),expected);
console.log('PASS: history import metrics, model identity, empty vs zero, duplicate, formula and quantity checks');
