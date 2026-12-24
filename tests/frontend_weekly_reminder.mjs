import assert from 'node:assert/strict';
import vm from 'node:vm';
import {dashboardSource} from './dashboard_source.mjs';

const dialog={open:false,close(){this.open=false;}};
const frame={hidden:true}, preferences=new Map();
const document={hidden:false,querySelector:s=>s==='#edit-dialog'?dialog:null,querySelectorAll:()=>[]};
const context=vm.createContext({document,window:{frameElement:frame},dialog,shown:[],localStorage:{
  getItem:key=>preferences.get(key),setItem:(key,value)=>preferences.set(key,value),
}});
const run=code=>vm.runInContext(code,context);
run(dashboardSource.split("document.addEventListener('click'")[0]);
run(`access.user='one';
  state={weekly_maintenance:{week_start:'2026-11-16',friday:'2026-11-20',overdue:[],
    items:[{brand:'智界',action:'pending'},{brand:'享界',action:'edited'}]}};
  api=async()=>({now,weekly_maintenance:state.weekly_maintenance});
  openDialog=html=>{shown.push(html);dialog.open=true;};
  let now='2026-11-18T23:59:59+08:00';`);

const poll=()=>run('pollDataStatus()');
frame.hidden=false;
await poll();
assert.equal(context.shown.length,0,'No Wednesday popup.');
run("state.weekly_maintenance.reminders=['智界'];now='2026-11-19T00:00:00+08:00';");
frame.hidden=true;
await poll();
frame.hidden=false;
for(const guard of ["page='history'",'gridDraft={}', 'entryEditing=true','access.canWrite=false','dialog.open=true']){
  run(guard);
  await poll();
  run("page='planning';gridDraft=null;entryEditing=false;access.canWrite=true;dialog.open=false;");
}
assert.equal(context.shown.length,0,'Hidden panels, other modules, editing, read-only access and dialogs defer the popup.');
await poll();
assert.match(context.shown[0],/本周计划量未维护/);
assert.match(context.shown[0],/智界维持上周/);
assert.doesNotMatch(context.shown[0],/享界/);
dialog.close();
await poll();
run("lastWeeklyReminder='';access.user='ONE';");
await poll();
assert.equal(context.shown.length,1,'Polling and a fresh page for the same account do not repeat a reminder.');
run("access.user='two';");
await poll();
assert.equal(context.shown.length,2,'Accounts have independent reminders.');
dialog.close();
run("now='2026-11-20T00:00:00+08:00';");
await poll();
assert.equal(context.shown.length,3,'Friday morning repeats even when the weekly status is unchanged.');
dialog.close();
run("delete state.weekly_maintenance.reminders;Object.assign(state.weekly_maintenance,{due:true,overdue:['智界']});");
await poll();
assert.equal(context.shown.length,3,'Friday cutoff does not trigger a second daily popup.');
run("now='2026-11-21T12:00:00+08:00';state.weekly_maintenance.overdue=[];");
await poll();
assert.equal(context.shown.length,3,'No outstanding brands.');
run(`state.weekly_maintenance.items=[
  {brand:'智界',action:'confirmed',owner:'甲',recorded_at:now},
  {brand:'享界',action:'corrected',owner:'乙',recorded_at:now},
  {brand:'尊界',action:'kept',owner:'丙',recorded_at:now}];
  showWeeklyMaintenance();`);
const completed=context.shown.at(-1);
assert.match(completed,/智界[\s\S]*计委已录入/);
assert.match(completed,/享界[\s\S]*已更正/);
assert.doesNotMatch(completed,/weekly-keep|未维护/);
console.log('PASS: weekly SOP popup, visibility, account, daily limit and cutoff.');
