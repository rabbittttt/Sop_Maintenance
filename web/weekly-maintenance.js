function weeklyProgress(week) {
  const count=week.items.filter(item=>item.action!=='pending').length;
  return button(`本周进度 <span>${count}/${week.items.length}</span>`,'weekly-open','small weekly-progress');
}

function weeklyNotice(week) {
  const brands=week.reminders??week.overdue;
  if(!brands.length)return '';
  const names=brands.map(esc).join('、');
  const deadline=week.due?'':'<span class="nowrap">（周五 15:00 截止）</span>';
  return `<div class="weekly-notice${week.due?'':' upcoming'}" role="status" aria-atomic="true"><span><strong>${names}</strong>计划代表本周未维护${deadline}</span>
    ${gridDraft?'':button('本周进度','weekly-open','small')}</div>`;
}

// Keep the daily dismissal separate from the shared weekly sign-off.
let lastWeeklyReminder = '';
function activeWeeklyReminder() {
  if(!$('#edit-dialog').open)return null;
  const section=$('#weekly-maintenance');
  return section?.dataset?.reminder==='true'?section:null;
}

function syncWeeklyReminder(now) {
  const week=state?.weekly_maintenance;
  if(page!=='planning'||!week||!access.canWrite||generationViewError||!canPollDataStatus())return;
  const pending=week.reminders??week.overdue;
  const section=activeWeeklyReminder();
  if(section){
    // Another representative may have completed a brand while the dialog was open.
    if(week.week_start!==section.dataset.week||!pending?.length)closeDialog();
    else {
      for(const row of $$('[data-week-brand]',section)){
        if(!pending.includes(row.dataset.weekBrand))row.remove();
        else if(week.due){
          const label=$('.weekly-state',row);
          label.textContent='未维护';
          label.classList.add('late');
        }
      }
      return;
    }
  }
  if(!pending?.length||document.activeElement?.matches?.('input,textarea,select,[contenteditable=true]'))return;
  const day=now?.slice(0,10);
  const key='sop-weekly-reminder';
  const token=accountPreferenceKey(key)+'/'+day;
  if(!day||lastWeeklyReminder===token||readBrowserPreference(key)===day)return;
  showWeeklyMaintenance(true);
  lastWeeklyReminder=token;
  writeBrowserPreference(key,day);
}

function showWeeklyMaintenance(reminder=false) {
  const week=state.weekly_maintenance;
  if(!week||gridDraft||page!=='planning')return;
  const items=reminder?week.items.filter(item=>item.action==='pending'):week.items;
  const labels={kept:'已维持上周',edited:'已修改',confirmed:'计委已录入',corrected:'已更正'};
  const rows=items.map(item=>{
    const pending=item.action==='pending', brand=esc(item.brand);
    const label=pending?(week.due?'未维护':'待维护'):labels[item.action]||'已维护';
    return `<div class="weekly-row" data-week-brand="${brand}">
      <div><strong>${brand}</strong><span class="weekly-state ${pending?(week.due?'late':''):'done'}">${label}</span>
        ${pending?'':`<small>${esc(item.owner)} · ${esc(dateText(item.recorded_at).slice(5,16))}</small>`}</div>
      <div class="toolbar">${pending?button('维持上周','weekly-keep','small',`data-brand="${brand}" aria-label="${brand}维持上周"`):''}
        ${button('修改计划','weekly-edit','small',`data-brand="${brand}" aria-label="修改${brand}计划"`)}</div>
    </div>`;
  }).join('');
  openDialog(`<section id="weekly-maintenance" data-week="${esc(week.week_start)}" data-reminder="${reminder}">
    <h2>${reminder?'本周计划量未维护':'本周进度'}</h2><div class="muted">${esc(week.week_start)} 当周 · ${esc(week.friday.slice(5))} 周五 15:00 截止</div>
    ${hasTrustedOperator()?'':`<label class="field">维护人<input id="weekly-owner" value="${esc(owner)}" maxlength="100" required></label>`}
    <div class="weekly-rows">${rows}</div><div class="inline-error" role="alert"></div>
  </section>`);
}

async function maintainWeek(action,el) {
  if(action==='weekly-open')return showWeeklyMaintenance();
  requireWrite();
  const section=$('#weekly-maintenance');
  if(!section||gridDraft||page!=='planning'||section.getAttribute('aria-busy')==='true')return;
  const name=el.dataset.brand;
  if(action==='weekly-edit'){
    closeDialog();
    await applyScopeChoice({brand:name,model:''});
    return bulkPlan();
  }
  const who=hasTrustedOperator()?access.user:$('#weekly-owner',section).value.trim();
  const error=$('.inline-error',section);
  if(!who){error.textContent='请填写维护人';return;}
  const controls=$$('button',section);
  controls.forEach(b=>b.disabled=true);
  section.setAttribute('aria-busy','true');
  error.textContent='';
  try{
    const result=await api('/api/weekly-maintenance/keep',{brand:name,owner:who,week_start:section.dataset.week});
    state.weekly_maintenance=result.weekly_maintenance;
    await syncViewRevisions();
    if(page==='planning'&&!gridDraft)planning();
    if(section.isConnected&&$('#edit-dialog').open)closeDialog();
    toast(result.weekly_pending?'已确认，周报等待重算':`${name}已确认维持上周`);
  }catch(err){
    error.textContent=err.message;
    section.removeAttribute('aria-busy');
    controls.forEach(b=>b.disabled=!access.canWrite);
  }
}
