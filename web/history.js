function snapshotBackupLabel(backup) {
  return ({ready:'Excel已备份',error:'Excel备份异常',pending:'Excel待完成'})[backup?.status]||'Excel状态未知';
}
function openSnapshotForm() {
  openDialog(`<form id="snapshot-form"><h2>保存临时计划快照</h2>
    <label class="field">快照名称<input id="snapshot-label" value="${esc(state.current_month)} SOP计划" required maxlength="200"></label>
    <div class="inline-error" role="alert"></div>
    <div class="dialog-actions">${button('取消','close-dialog')}<button class="button primary" type="submit">保存快照</button></div></form>`);
  const form=$('#snapshot-form'), label=$('#snapshot-label',form), save=$('button[type="submit"]',form);
  form.onsubmit=async event=>{
    event.preventDefault();
    if(save.disabled)return;
    if(!label.value.trim()){
      $('.inline-error',form).textContent='请输入快照名称';
      label.focus();
      return;
    }
    save.disabled=true;
    save.textContent='正在保存…';
    let saved;
    try{
      saved=await api('/api/snapshots',{label:label.value.trim()});
    }catch(error){
      if(form.isConnected&&$('#edit-dialog').open)$('.inline-error',form).textContent=error.message;
      else toast(error.message,true);
      save.disabled=!access.canWrite;
      save.textContent='保存快照';
      return;
    }
    const selectSaved=form.isConnected&&$('#edit-dialog').open;
    if(selectSaved)closeDialog();
    const status=saved.excel_backup?.status;
    try{
      await syncViewRevisions();
      await historyPage(selectSaved?saved:null);
      toast(status==='ready'?'快照和 Excel 备份已保存':status==='error'?'快照已保存，Excel 备份异常':'快照已保存',status==='error');
    }catch(error){
      toast(`快照已保存，档案刷新失败：${error.message}`,true);
    }
  };
}
function committeeModelInfo(modelKey){
  if(modelKey.startsWith('[')){
    try{
      const [type,parent,brand,model]=JSON.parse(modelKey);
      if(type==='member')return {brand,parent,name:`${brand} · ${model} · 单代际（${parent}）`};
    }catch{/* The stored model key is still safe to display as text. */}
  }
  return {brand:modelKey.split('|',1)[0],name:modelKey.replace('|',' · ')};
}
function committeeModelName(modelKey){
  return committeeModelInfo(modelKey).name;
}
function committeeScopeName(decision){
  if(decision.scope==='all')return '全部';
  if(decision.scope==='brands')return [...(decision.brands||[])].sort(compareBrands).join('、');
  const keys=decision.model_keys||[];
  return keys.length===1?committeeModelName(keys[0]):'按车型';
}
function committeeHistoryMonths({start_month,end_month}){
  if(!start_month||!end_month)return '';
  return ` · 计划月份 ${start_month===end_month?start_month:`${start_month}—${end_month}`}`;
}
function committeeBatchTitle(item){
  return `${item.period} · ${committeeLevelLabel(item.level,item.brand)} · 第 ${item.meeting_no??1} 次`;
}
let committeeHistoryById=new Map();
let historyFilterQuery='',historyFilterLevel='';
let pendingCommitteeEntry=null;
let committeeUpdates;
try{
  if(globalThis.window?.BroadcastChannel){
    committeeUpdates=new window.BroadcastChannel('sop-committee-updates');
    committeeUpdates.onmessage=()=>{if(page==='history')void pollDataStatus();};
  }
}catch{/* Storage isolation can disable messaging. The usual refresh checks still run. */}
function notifyCommitteeUpdate(){
  // Other tabs re-read their own selected meeting. Never broadcast business data.
  try{committeeUpdates?.postMessage('saved');}catch{/* The server already confirmed this save. */}
}
function rememberCommitteeEntry(saved,changes){
  const id=saved.decision_id??changes[0]?.decision_id;
  if(id){
    currentCommitteeDecision=null;
    pendingCommitteeEntry={id,cell:changes.length===1?changes[0]:null};
  }
  notifyCommitteeUpdate();
}
function committeeHistory(items,filledCounts={}){
  if(!state.committee)return '';
  const batches=new Map();
  for(const item of items){
    const title=committeeBatchTitle(item);
    if(!batches.has(title))batches.set(title,[]);
    batches.get(title).push(item);
  }
  const record=(item,title)=>{
    const count=filledCounts[item.id]??item.model_count;
    const badge=item.correction_status||count+' 个车型';
    const scope=committeeScopeName(item),scopeText=scope+committeeHistoryMonths(item);
    const date=item.meeting_date||'待补填';
    const meta=`录入 ${dateText(item.recorded_at)} · ${item.owner}`;
    const search=[title,`决议日 ${item.meeting_date||'待补填'}`,`#${item.id}`,badge,scopeText,
      (item.brands||[]).join(' '),(item.model_keys||[]).map(committeeModelName).join(' '),meta].join(' ');
    const description=`记录 #${item.id} · 决议日 ${date} · ${scopeText} · ${badge} · ${meta}`;
    return `<button class="snapshot-item committee-entry" type="button" data-committee-decision="${esc(item.id)}"
      data-committee-level="${esc(item.level)}" data-search="${esc(search)}" title="${esc(description)}" aria-label="${esc(description)}">
      <span>#${esc(item.id)}</span><span>${esc(item.meeting_date?date.slice(5):date)}</span>
      <strong>${esc(scope)}</strong><span class="badge neutral">${esc(badge)}</span></button>`;
  };
  const records=[...batches].map(([title,batch])=>{
    const first=batch.find(item=>item.correction_status!=='已作废')||batch[0];
    return `<section class="committee-batch"><h3><button type="button" class="snapshot-item committee-meeting" data-committee-batch="${esc(first.id)}">
      <span>${esc(title)}</span><span>合集</span></button></h3>${batch.map(item=>record(item,title)).join('')}</section>`;
  }).join('');
  return `<section class="card page-section"><div class="panel-head"><h2>计委记录</h2><span class="history-filter-count" id="committee-filter-count" hidden></span><button type="button" class="button small" id="open-adjustments" data-page="adjustments">计委调整复盘</button></div>${records?`<div class="snapshot-list">${records}<div class="empty-state compact filter-empty" id="committee-filter-empty" hidden>无匹配的计委记录</div></div>`:'<div class="empty-state">暂无计委记录</div>'}</section>`;
}
const adjustmentView={model:'',brand:'',month:''};
const adjustmentScope={model:'车型',member:'单代际',summary:'汇总代际'};
function adjustmentTable(label,headers,metrics){
  const columns=headers.map(title=>`<th scope="col">${title}</th>`).join('');
  const body=metrics.map(([name,values])=>`<tr><th scope="row">${name}</th>${values.map(value=>`<td>${value}</td>`).join('')}</tr>`).join('');
  return `<div class="table-scroll adjustment-scroll" tabindex="0" aria-label="${label}"><table class="detail-table" aria-label="${label}"><thead><tr><th scope="col">指标</th>${columns}</tr></thead><tbody>${body}</tbody></table></div>`;
}
function adjustmentSigned(value){
  return value>0?`+${fmt(value)}`:fmt(value);
}
function adjustmentResult(gain,text=adjustmentSigned(gain)){
  const tone=gain>0?'better':gain<0?'worse':'neutral';
  return `<strong class="adjustment-${tone}">${text}</strong>`;
}
function adjustmentLevel(level){
  return '一二三'[level-1]+'级计委';
}
function adjustmentSummary(rows){
  if(!rows.length)return '<div class="empty-state compact">暂无可比车次</div>';
  const rate=(count,row)=>{
    const changes=row.up+row.down;
    return changes?`${pct(count*100/changes)}<small>${fmt(count)} / ${fmt(changes)} 次</small>`:'—';
  };
  const headers=rows.map(row=>`${row.lead_days<0?'月初后':'提前'} ${fmt(Math.abs(row.lead_days))} 天<small>${adjustmentLevel(row.level)} · ${esc(adjustmentScope[row.scope])}</small><small>${esc(row.status)} · ${esc(row.basis)}</small>`);
  return adjustmentTable('各提前期调整效果',headers,[
    ['调整有效率',rows.map(row=>rate(row.improved,row))],
    ['净改善（台）',rows.map(row=>adjustmentResult(row.gain))],
    ['反复调整率',rows.map(row=>rate(row.reversal,row))],
    ['恶化率',rows.map(row=>rate(row.worsened,row))],
    ['上调 / 下调（次）',rows.map(row=>`${fmt(row.up)} / ${fmt(row.down)}`)],
    ['调回原量（次）',rows.map(row=>fmt(row.returned))],
    ['未调量（次）',rows.map(row=>fmt(row.unchanged))],
    ['调整前绝对偏差（台）',rows.map(row=>fmt(row.before_error))],
    ['调整后绝对偏差（台）',rows.map(row=>fmt(row.after_error))],
    ['可比车次 / 车型数',rows.map(row=>`${fmt(row.samples)} / ${fmt(row.models)}`)],
  ]);
}
function adjustmentRecords(step){
  if(!step.records.length)return `截止 ${esc(dateText(step.cutoff_at))}<small>归档 ${esc(dateText(step.created_at))}</small>`;
  return step.records.map(record=>{
    const decision=record.day!==step.day?`<small>决议日 ${esc(record.day||'缺失')}</small>`:'';
    const corrected=record.dated_at&&record.dated_at!==record.recorded_at?`<small>日期维护 ${esc(dateText(record.dated_at))}</small>`:'';
    return `<div>#${esc(record.id)} · ${fmt(record.plan)} 台<small>${esc(dateText(record.recorded_at))}</small>${decision}${corrected}</div>`;
  }).join('');
}
function adjustmentGrade(step){
  if(step.gain==null)return '—';
  const result=!step.delta?'未调量':step.gain>0?'改善':step.gain<0?'恶化':'持平';
  return adjustmentResult(step.gain,result);
}
function adjustmentStepTable(steps,receipt,exceptions=false){
  if(!steps.length)return '<div class="empty-state compact">暂无可排序记录</div>';
  const headers=steps.map(step=>{
    const meeting=step.level?`${esc(committeeLevelLabel(step.level,step.brand))} · 第 ${fmt(step.meeting_no)} 次`:esc(step.label);
    const period=step.period&&step.period!==step.day?.slice(0,7)?`<small>期次 ${esc(step.period)}</small>`:'';
    return `${esc(step.day||'日期缺失')}<small>${meeting}</small>${period}`;
  });
  const metrics=[['计划量（台）',steps.map(step=>fmt(step.plan))]];
  if(!exceptions){
    metrics.push(['调整量（台）',steps.map(step=>adjustmentSigned(step.delta))]);
    if(receipt!=null){
      metrics.push(
        ['实际入库（台）',steps.map(()=>fmt(receipt))],
        ['绝对偏差（台）',steps.map(step=>fmt(Math.abs(step.plan-receipt)))],
        ['净改善（台）',steps.map(step=>adjustmentResult(step.gain))],
        ['调整评价',steps.map(adjustmentGrade)],
      );
    }
  }
  metrics.push(
    ['距月初（天）',steps.map(step=>fmt(step.lead_days))],
    ['标记',steps.map(step=>[step.issue,...step.flags,step.basis].filter(Boolean).map(esc).join('<br>')||'—')],
    ['记录 / 录入时间',steps.map(adjustmentRecords)],
  );
  return adjustmentTable(exceptions?'异常与缺失记录':'逐次调整',headers,metrics);
}
function adjustmentSeriesDetail(row){
  const counts=row.counts;
  const excluded=row.issues;
  return `<div class="adjustment-counts">上调 ${fmt(counts.up)} 次 · 下调 ${fmt(counts.down)} 次 · 未调量 ${fmt(counts.unchanged)} 次 · 方向反复 ${fmt(counts.reversal)} 次 · 调回原量 ${fmt(counts.returned)} 次</div>
    ${adjustmentStepTable(row.steps,row.receipt)}
    ${excluded.length?`<h4 class="adjustment-issues">异常与缺失记录（${excluded.length}）</h4>${adjustmentStepTable(excluded,null,true)}`:''}`;
}
function adjustmentMeetings(rows,brand=''){
  const columns=new Map();
  const index=rows.map(row=>{
    const cells=new Map();
    for(const step of row.steps){
      if(!step.level)continue; // A pre-meeting snapshot is specific to this series.
      if(brand&&step.brand&&step.brand!==brand)continue;
      const key=JSON.stringify([step.day,step.period,step.level,step.meeting_no,step.brand||'']);
      columns.set(key,step);
      cells.set(key,step);
    }
    return cells;
  });
  const ordered=[...columns].sort(([,a],[,b])=>a.day.localeCompare(b.day)||b.level-a.level||a.meeting_no-b.meeting_no||compareBrands(a.brand||'',b.brand||''));
  return {ordered,index};
}
function adjustmentMatrix(rows,brand='',rowIndices=null,meetingsData=null){
  if(!rows.length)return '<div class="empty-state compact">暂无符合条件的车型记录</div>';
  const {ordered,index}=meetingsData||adjustmentMeetings(rows,brand);
  const months=new Map();
  const starts=new Set();
  const meetings=ordered.map(([key,step])=>{
    const month=step.day.slice(0,7);
    if(!months.has(month))starts.add(key);
    months.set(month,(months.get(month)||0)+1);
    const number=step.meeting_no>1?` · ${fmt(step.meeting_no)}`:'';
    return `<th scope="col" class="${starts.has(key)?'adjustment-group':''}" title="${esc(step.label)}">${esc(committeeLevelLabel(step.level,step.brand))}${number}<small>${esc(step.day.slice(5).replace('-','/'))}</small></th>`;
  }).join('');
  const groups=[...months].map(([month,n])=>`<th scope="colgroup" colspan="${n}">${esc(month.slice(0,4))}年${Number(month.slice(5))}月</th>`).join('');
  const metrics=[['plan','计划量',fmt],['delta','调整量',adjustmentSigned],['gain','净改善',adjustmentResult]];
  const missing='<span class="adjustment-missing">—</span>';
  const body=rows.map((row,i)=>{
    const rowIndex=rowIndices?rowIndices[i]:i;
    const name=committeeModelName(row.model_key);
    const issue=row.issues.length?`<small class="adjustment-alert">异常 ${row.issues.length}</small>`:'';
    const scope=row.scope==='summary'?'<small>汇总代际</small>':'';
    const model=`<th scope="rowgroup" rowspan="3" class="adjustment-model">
      <button type="button" data-adjustment-row="${rowIndex}" aria-haspopup="dialog">${esc(name)}${scope}${issue}</button></th>`;
    const receipt=`<td rowspan="3" class="adjustment-receipt" title="${esc(row.status)}">${row.receipt==null?missing:fmt(row.receipt)}</td>`;
    const lines=metrics.map(([field,title,format],line)=>{
      const cells=ordered.map(([key])=>{
        const value=index[i].get(key)?.[field];
        return `<td class="${starts.has(key)?'adjustment-group':''}">${value==null?missing:format(value)}</td>`;
      }).join('');
      return `<tr class="adjustment-${field}">${line===0?model:''}<th scope="row" class="adjustment-metric">${title}</th>
        ${cells}${line===0?receipt:''}</tr>`;
    }).join('');
    return `<tbody>${lines}</tbody>`;
  }).join('');
  const span=ordered.length?2:1;
  const pane=meetingsData?'class="table-scroll adjustment-brand-table"':'class="table-scroll adjustment-grid" tabindex="0"';
  return `<div ${pane} aria-label="${esc(brand?`${brand}车型计委对比`:'车型计委对比')}">
    <table class="adjustment-matrix" style="--meetings:${ordered.length}">
      <colgroup><col class="adjustment-model"><col class="adjustment-metric"></colgroup>
      ${[...months.values()].map(n=>`<colgroup span="${n}"></colgroup>`).join('')}
      <colgroup><col class="adjustment-receipt"></colgroup>
      <thead><tr><th rowspan="${span}" scope="col" class="adjustment-model">车型</th>
        <th rowspan="${span}" scope="col" class="adjustment-metric">指标</th>${groups}
        <th rowspan="${span}" scope="col" class="adjustment-receipt">实际入库</th></tr>
        ${meetings?`<tr>${meetings}</tr>`:''}</thead>${body}
    </table></div>`;
}
function adjustmentBrandSections(rows,brandOf){
  if(!rows.length)return '<div class="empty-state compact">暂无符合条件的车型记录</div>';
  const groups=[];
  const byBrand=new Map();
  rows.forEach((row,index)=>{
    const brand=brandOf(row);
    let group=byBrand.get(brand);
    if(!group){
      group={brand,rows:[],indices:[]};
      byBrand.set(brand,group);
      groups.push(group);
    }
    group.rows.push(row);
    group.indices.push(index);
  });
  if(groups.length===1)return adjustmentMatrix(groups[0].rows,groups[0].brand,groups[0].indices);
  let widest=0;
  const sections=groups.map(({brand,rows:groupRows,indices})=>{
    const meetingsData=adjustmentMeetings(groupRows,brand);
    const count=meetingsData.ordered.length;
    widest=Math.max(widest,count);
    return `<section class="adjustment-brand-group" data-adjustment-brand="${esc(brand)}">
      <div class="adjustment-brand-head"><h3>${esc(brand)}</h3><span class="adjustment-note">${fmt(groupRows.length)} 个车型 · ${count?`${fmt(count)} 场计委`:'暂无可排序计委'}</span></div>
      ${adjustmentMatrix(groupRows,brand,indices,meetingsData)}
    </section>`;
  }).join('');
  return `<div class="table-scroll adjustment-grid" tabindex="0" aria-label="各品牌车型计委对比" style="--meetings:${widest}">${sections}</div>`;
}
function renderAdjustments(host,{series,summary},view){
  const months=[...new Set(series.map(row=>row.month))].sort().reverse();
  if(!months.includes(view.month)){
    const settled=new Set(series.filter(row=>row.receipt!=null).map(row=>row.month));
    view.month=months.find(month=>settled.has(month))||months.find(month=>month<=state.current_month)||months.at(-1)||'';
  }
  const tools=$('#page-tools');
  tools.innerHTML=`
    <label class="field inline-field">目标月<select id="adjustment-month" ${months.length?'':'disabled'}>${months.map(month=>opt(month,month,view.month)).join('')||opt('','—','')}</select></label>
    <label class="field inline-field">品牌<select id="adjustment-brand"></select></label>
    <label class="field inline-field">车型<select id="adjustment-model"></select></label>
    <div class="toolbar adjustment-actions"><span class="adjustment-note">单位（台）</span>
      <button class="button small" id="adjustment-summary" type="button" aria-haspopup="dialog">全样本汇总</button></div>`;
  host.innerHTML=pageHeading('adjustments')+'<section class="card adjustment-report" id="adjustment-series"></section>';
  const results=$('#adjustment-series',host);
  const monthSelect=$('#adjustment-month',tools),brandSelect=$('#adjustment-brand',tools),modelSelect=$('#adjustment-model',tools);
  const names=new Map(series.map(row=>[row.model_key,committeeModelName(row.model_key)]));
  const brandOf=row=>committeeModelInfo(row.model_key).brand;
  let current=[],filtered=[];
  const showSeries=()=>{
    filtered=current.filter(row=>(!view.brand||brandOf(row)===view.brand)&&(!view.model||row.model_key===view.model));
    results.innerHTML=adjustmentBrandSections(filtered,brandOf);
  };
  const showBrand=()=>{
    const models=[...new Set(current.filter(row=>!view.brand||brandOf(row)===view.brand).map(row=>row.model_key))];
    if(!models.includes(view.model))view.model='';
    modelSelect.innerHTML=opt('','全部车型',view.model)+models.map(key=>opt(key,names.get(key),view.model)).join('');
    showSeries();
  };
  const showMonth=()=>{
    current=series.filter(row=>row.month===monthSelect.value);
    current.sort((a,b)=>compareBrands(brandOf(a),brandOf(b))||
      names.get(a.model_key).localeCompare(names.get(b.model_key),'zh-CN',{numeric:true}));
    const available=[...new Set(current.map(brandOf))];
    if(!available.includes(view.brand))view.brand='';
    brandSelect.innerHTML=opt('','全部品牌',view.brand)+available.map(name=>opt(name,name,view.brand)).join('');
    showBrand();
  };
  results.onclick=event=>{
    const button=event.target.closest('[data-adjustment-row]');
    if(!button)return;
    const row=filtered[Number(button.dataset.adjustmentRow)];
    openDialog(`<section class="adjustment-detail"><h2>${esc(committeeModelName(row.model_key))} · ${esc(row.month)}</h2>
      <div class="adjustment-note">${esc(adjustmentScope[row.scope])} · ${esc(row.status)}${row.receipt!=null?` · 入库 ${fmt(row.receipt)} 台`:''}${row.net!=null?` · 净改善 ${adjustmentResult(row.net)} 台`:''}</div>
      ${adjustmentSeriesDetail(row)}</section>`);
  };
  $('#adjustment-summary',tools).onclick=()=>openDialog(`<section class="adjustment-detail"><h2>全样本汇总</h2>${adjustmentSummary(summary)}</section>`);
  modelSelect.onchange=e=>{view.model=e.target.value;showSeries();};
  brandSelect.onchange=e=>{view.brand=e.target.value;showBrand();};
  monthSelect.onchange=e=>{view.month=e.target.value;showMonth();};
  showMonth();
}
async function adjustmentsPage(){
  clearPageTools();
  const request=++activeRequest,host=$('#app');
  host.innerHTML='<div class="loading-state" role="status"><span class="loading-spinner" aria-hidden="true"></span><strong>正在读取计委调整记录</strong></div>';
  try{
    const report=await api('/api/committee-adjustments');
    if(page==='adjustments'&&request===activeRequest)renderAdjustments(host,report,adjustmentView);
  }catch(error){
    if(page==='adjustments'&&request===activeRequest)host.innerHTML=`<div class="empty-state" role="alert">${esc(error.message)}</div>`;
  }
}
function committeeComparisonRows(rows){
  const groups=new Map();
  for(const row of rows){
    const key=JSON.stringify([row.model_key,row.month]);
    if(!groups.has(key))groups.set(key,{model_key:row.model_key,month:row.month,
      brand:committeeModelInfo(row.model_key).brand,amounts:new Map(),values:[]});
    const group=groups.get(key);
    group.amounts.set(row.decision_id,row.sop);
    if(row.sop!=null)group.values.push(row.sop);
  }
  return [...groups.values()].map(group=>{
    const {values}=group;
    const conflict=new Set(values).size>1;
    const status=conflict?'数量冲突':!values.length?'—':
      values.length<group.amounts.size?'已补录':values.length===1?'单条记录':'一致';
    const spread=values.length>1?Math.max(...values)-Math.min(...values):null;
    return {...group,conflict,status,spread,sop:conflict?null:values[0]??null};
  }).sort((a,b)=>compareBrands(a.brand,b.brand)||Number(b.conflict)-Number(a.conflict));
}
function openCommitteeComparison(decision,groups,recordIds){
  const models=[...new Set(groups.map(row=>row.model_key))];
  const months=[...new Set(groups.map(row=>row.month))].sort();
  const records=[...recordIds].sort((a,b)=>a-b).map(id=>{
    const item=committeeHistoryById.get(id);
    const recorded=item?.recorded_at?dateText(item.recorded_at):'';
    const info=esc([item?.owner,recorded.slice(5,16)].filter(Boolean).join(' · '));
    const title=esc([item?.owner,recorded&&'录入 '+recorded].filter(Boolean).join(' · '));
    const label=`<span${id===decision.id?' class="check-selected"':''}>#${esc(id)}${id===decision.id?' · 已选':''}</span>`;
    return {id,header:`<th scope="col" class="number" title="${title}">记录 ${label}<small>${info}</small></th>`,
      mobile:`<span class="check-mobile">${label}　${info}</span>`};
  });
  openDialog(`<section id="committee-comparison"><h2>同次计委决策核对</h2>
    <p class="subtitle">${esc(committeeBatchTitle(decision))} · ${records.length} 条记录 · 计委量（台）</p>
    <div class="check-toolbar">
      <div class="segmented" role="group" aria-label="核对范围">
        <button type="button" aria-pressed="true">全部 <span></span></button>
        <button type="button" aria-pressed="false">仅看冲突 <span></span></button>
      </div>
      <select class="control" aria-label="车型">${opt('','全部车型','')}${models.map(key=>opt(key,committeeModelName(key),'')).join('')}</select>
      <select class="control" aria-label="目标月">${opt('','全部目标月','')}${months.map(m=>opt(m,m,'')).join('')}</select>
    </div>
    <div class="table-scroll" tabindex="0" aria-label="同次计委决策核对"><table class="detail-table">
      <thead><tr><th scope="col">品牌 / 车型</th><th scope="col">目标月</th><th scope="col">核对结果</th>
        <th scope="col" class="number">最大差额</th>${records.map(r=>r.header).join('')}</tr></thead>
      <tbody></tbody></table>
      <div class="empty-state compact" role="status" hidden></div>
    </div></section>`);
  const panel=$('#committee-comparison');
  const [model,month]=$$('select',panel);
  const [all,conflicts]=$$('.segmented button',panel);
  const renderRow=group=>{
    const cells=records.map(({id,mobile})=>{
      const value=group.amounts.get(id);
      const text=!group.amounts.has(id)?'未覆盖':value==null?'—':fmt(value);
      return `<td class="number check-amount${value==null?' check-missing':''}">${mobile}<span>${text}</span></td>`;
    }).join('');
    return `<tr${group.conflict?' class="check-conflict"':''}>
      <th scope="row">${esc(committeeModelName(group.model_key))}</th><td class="check-month">${esc(group.month)}</td>
      <td class="check-status">${group.conflict?`<span class="badge warn">${group.status}</span>`:group.status}</td>
      <td class="number check-spread"><span class="check-mobile">最大差额 </span>${fmt(group.spread)}</td>${cells}</tr>`;
  };
  function render(){
    const filtered=groups.filter(g=>(!model.value||g.model_key===model.value)&&(!month.value||g.month===month.value));
    const issues=filtered.filter(g=>g.conflict);
    const onlyConflicts=conflicts.getAttribute('aria-pressed')==='true';
    const visible=onlyConflicts?issues:filtered;
    $('span',all).textContent=filtered.length;
    $('span',conflicts).textContent=issues.length;
    $('tbody',panel).innerHTML=visible.map(renderRow).join('');
    const empty=$('.empty-state',panel);
    empty.hidden=visible.length>0;
    if(!visible.length)empty.textContent=filtered.length?'所选范围内没有数量冲突':'所选车型在该月没有记录';
    $('.table-scroll',panel).scrollTop=0;
  }
  for(const button of [all,conflicts])button.onclick=()=>{
    all.setAttribute('aria-pressed',String(button===all));
    conflicts.setAttribute('aria-pressed',String(button===conflicts));
    render();
  };
  model.onchange=month.onchange=render;
  render();
}
// Plan snapshots retain their frozen monthly cells. Committee months follow the annual split.
function archiveColumns(months,asOf='',source='',committee=false){
  const columns=[];
  let period=[];
  for(const [i,month] of months.entries()){
    const year=month.slice(0,4);
    columns.push(committee?{month,actual:month<asOf}:{month});
    period.push(month);
    if(months[i+1]?.slice(0,4)!==year){
      const prior=yearMonths(year).filter(m=>m<asOf);
      const planned=period.filter(m=>m>=asOf);
      const title=asOf?`${source} ${asOf} · ${year}年${prior.length?'前 '+prior.length+' 个月按实际入库量汇总':'按原计划汇总'}`:'仅汇总已填数量';
      columns.push({year,period,prior,planned,title});
      period=[];
    }
  }
  return columns;
}
function archiveSheet(label,columns,rows,versions=true){
  const yearCount=columns.filter(c=>c.year).length;
  const headers=columns.map(({month,year,title,actual})=>{
    if(year)return `<th scope="col" class="annual-total calendar-plan" title="${esc(title)}">${esc(year)}总计</th>`;
    const tag=actual===undefined?'':actual?'实际入库':versions?'版本计划':'计委量';
    return `<th scope="col"${actual?' class="past-month"':''}>${esc(shortMonth(month))}${tag?`<span class="month-tag">${tag}</span>`:''}</th>`;
  }).join('');
  return `<div class="annual-sheet archive-sheet"><div class="table-scroll" tabindex="0" aria-label="${esc(label)}">
    <table class="plan-table" style="--plan-month-count:${columns.length-yearCount};--archive-years:${yearCount}"><thead><tr>
    <th scope="col" class="sticky-name">品牌 / 车型${versions?' / 版本':''}</th>
    <th scope="col" class="sticky-metric">指标（台）</th>${headers}</tr></thead>${rows}</table></div></div>`;
}
function archiveGroups(rows,identity){
  const groups=new Map();
  for(const row of rows){
    const id=identity(row);
    if(!groups.has(id))groups.set(id,new Map());
    groups.get(id).set(row.month,row);
  }
  return groups;
}
function archiveLabel(name,version){
  return `<span class="archive-model">${esc(name)}</span>${version?`<span class="archive-version">${esc(version)}</span>`:''}`;
}
function archiveSum(rows){
  const sum={};
  for(const row of rows){
    if(!row)continue;
    if(row.conflict)sum.conflict=true;
    if(row.partial)sum.partial=true;
    for(const field of ['sop','forecast','actual_receipt']){
      if(row[field]!=null)sum[field]=(sum[field]??0)+row[field];
    }
  }
  return sum;
}
function archiveMonthlyTotals(groups,months){
  return new Map(months.map(month=>[month,archiveSum(groups.map(cells=>cells.get(month)))]));
}
function archiveWithTotals(items,byBrand,months){
  const lines=[];
  let previous;
  for(const item of items){
    const brand=item.brand||'未归类';
    if(brand!==previous){
      lines.push({brand,rowClass:'group-row',label:esc(brand)+'总计',cells:byBrand.get(brand)||new Map()});
      previous=brand;
    }
    lines.push({item});
  }
  if(items.length)lines.push({rowClass:'total-row',label:'全部总计',cells:archiveMonthlyTotals([...byBrand.values()],months)});
  return lines;
}
function archiveYear(column,cells,receipts){
  const {period,prior,planned}=column;
  const result=archiveSum(period.map(m=>cells.get(m)));
  if(!prior.length)return result;
  const actuals=prior.map(m=>receipts?.get(m));
  const actual=archiveSum(actuals),plan=archiveSum(planned.map(m=>cells.get(m)));
  const known=actuals.filter(row=>row?.sop!=null).length;
  const quantity=n=>n==null?'—':fmt(n)+' 台';
  const parts=[`实际入库 ${quantity(actual.sop)}（${known}/${prior.length} 个月）`];
  if(planned.length)parts.push('计划 '+quantity(plan.sop));
  if(known<prior.length||actual.partial||plan.partial)parts.push('仅合计已知数量');
  // Keep the other metrics (including the archived receipt row) on their original calendar.
  return {...result,sop:archiveSum([actual,plan]).sop,conflict:plan.conflict,annualTitle:parts.join(' · ')};
}
function archiveMetricRows(label,columns,cells,metrics,{committee=false,infoFields=[],rowClass='model-row',modelKey,receipts}={}){
  const data=columns.map(col=>col.year?archiveYear(col,cells,receipts):
    col.actual?receipts?.get(col.month):cells.get(col.month));
  // Each group owns its name column, including optional maintenance fields.
  const rows=[...metrics,...infoFields].map(([field,name],i)=>{
    const primary=field==='sop',info=i>=metrics.length;
    const caption=i?'':`<th scope="rowgroup" class="sticky-name" rowspan="0">${label}</th>`;
    const values=columns.map(({year,period,actual},index)=>{
      const row=data[index],value=row?.[field];
      if(actual){
        const title=value==null?'无已结算入库量':row.partial?'仅合计已结算入库量':'已结算实际入库量';
        return `<td class="number closed-month past-month" title="${title}">${value==null?'<span class="missing">—</span>':fmt(value)}</td>`;
      }
      const annual=year?' annual-total calendar-plan':'';
      if(info)return `<td class="archive-text${annual}">${esc(value||'')}</td>`;
      if(year||rowClass!=='model-row'){
        const conflict=primary&&row?.conflict;
        const title=conflict?'含冲突量，无法合计':primary&&row?.annualTitle?esc(row.annualTitle):year?
          `${esc(year)}年 · 已填 ${period.filter(m=>cells.get(m)?.[field]!=null).length} 个月`:'仅汇总已填数量';
        const number=value==null?'<span class="missing">—</span>':fmt(value);
        return `<td class="number${annual}" title="${title}">${conflict?'有冲突':number}</td>`;
      }
      if(committee&&row?.conflict){
        const entries=[...row.amounts].map(([id,qty])=>
          `<span><small>#${esc(id)}</small> ${qty==null?'—':fmt(qty)}</span>`).join('');
        return `<td class="number committee-conflict"><strong>数量冲突</strong>${entries}</td>`;
      }
      if (committee && row && value==null) return '<td class="number" aria-label="未填写"><span class="missing">—</span></td>';
      const missing=!row?'未覆盖':field==='actual_receipt'?'暂无入库量':'待维护';
      const number=value==null?`<span class="missing" title="${missing}">—</span>`:fmt(value);
      return `<td class="number"${primary&&row?.partial?' title="仅已知项合计，仍有缺项"':''}>${number}</td>`;
    }).join('');
    return `<tr${modelKey?` data-archive-model="${esc(modelKey)}"`:''} class="${rowClass} ${primary?'metric-plan-row':'metric-lock-row'}${info?' archive-info':''}">
      ${caption}<td class="sticky-metric"${field==='forecast'?' title="计划代表预测销量"':''}><span class="metric-label${primary?' plan-label':''}">${name}</span></td>${values}</tr>`;
  }).join('');
  return `<tbody>${rows}</tbody>`;
}
function archiveContributions(models,summaryModels){
  const contributions=new Map();
  for(const [id,cells] of models){
    const {brand,parent}=committeeModelInfo(id);
    if(!contributions.has(brand))contributions.set(brand,[]);
    const parentCells=parent&&models.get(summaryModels[parent]);
    const counted=parentCells?new Map([...cells].filter(([month])=>{
      const total=parentCells.get(month);
      return total?.sop==null&&!total?.conflict;
    })):cells;
    contributions.get(brand).push({id,cells:counted});
  }
  return contributions;
}
function archiveBrandTotals(contributions,months){
  return new Map([...contributions].map(([brand,groups])=>[brand,archiveMonthlyTotals(groups.map(g=>g.cells),months)]));
}
function archiveReceipts(columns,modelKeys,summaryModels,aliases={}){
  const months=columns.flatMap(c=>c.prior||[]);
  const models=new Map();
  function amounts(index,id){
    return new Map(months.map(month=>{
      const sop=confirmedReceipt(index.get(key(id,month)));
      return [month,{sop,partial:sop==null}];
    }));
  }
  for(const id of new Set(modelKeys))models.set(id,amounts(modelReceipts,aliases[id]||id));
  const contributions=archiveContributions(models,summaryModels);
  const brands=archiveBrandTotals(contributions,months);
  const total=archiveMonthlyTotals([...brands.values()],months);
  const catalog=new Map(allProducts().map(p=>[p.id,p]));
  return {
    contributions,
    model:id=>models.get(id),
    aggregate:brand=>brand?brands.get(brand):total,
    version(product,id){
      const live=catalog.get(product.id);
      if(live&&modelGroupKey(live)===(aliases[id]||id)&&live.version===product.version)
        return amounts(versionReceipts,product.id);
    }
  };
}
function committeeReceipts(columns,models,summaryModels,aliases={}){
  // A backfill can store only the edited models. Earlier receipts cover the
  // entire reported brand, regardless of how the meeting was entered.
  const reported=new Set([...models.keys()].map(id=>committeeModelInfo(id).brand));
  const current=id=>aliases[id]||id;
  const prior=new Set(columns.flatMap(c=>c.prior||[]));
  const ids=new Map([...models.keys()].map(id=>[current(id),id]));
  for(const receipt of modelReceipts.values()){
    const id=receipt.model_key;
    if(ids.has(id)||!prior.has(receipt.month)||confirmedReceipt(receipt)==null)continue;
    const {brand}=committeeModelInfo(id);
    if(reported.has(brand))ids.set(id,id);
  }
  // The ledger also contains parent totals derived from members outside the meeting.
  const parents={...summaryModels};
  for(const p of allProducts()){
    if(p.summary_generation&&!p.read_only&&!parents[p.summary_generation])
      parents[p.summary_generation]=modelGroupKey(p);
  }
  for(const name of Object.keys(parents))parents[name]=ids.get(current(parents[name]))||parents[name];
  return archiveReceipts(columns,ids.values(),parents,aliases);
}
function committeeCalendar(decision,records,rows){
  const monthsHeld=new Set(records.map(d=>d?.meeting_date?.slice(0,7)).filter(Boolean));
  const asOf=monthsHeld.size===1?[...monthsHeld][0]:decision.period;
  // A prior month's frozen SOP may itself be an old receipt correction. It cannot
  // establish a plan for this meeting or fill a missing settled receipt.
  const plans=filledCommitteeModels(rows.filter(row=>row.month>=asOf));
  const models=archiveGroups(plans,row=>row.model_key||modelGroupKey(row));
  const months=[...new Set([...yearMonths(asOf.slice(0,4)),...plans.map(row=>row.month)])].sort();
  const columns=archiveColumns(months,asOf,monthsHeld.size===1?'决议月':'按计委期次',true);
  return {models,months,columns};
}
function committeeSheets({models,months,columns},{products=[],plans=[],decision,summary_models={}},combined){
  if(!models.size)return '';
  const batchKey=committeeBatchKey(decision);
  const receipts=committeeReceipts(columns,models,summary_models,state.committee?.model_aliases?.[batchKey]);
  const items=[...models].map(([id,cells])=>({...committeeModelInfo(id),cells,modelKey:id}));
  for(const groups of receipts.contributions.values()){
    for(const {id,cells} of groups){
      if(!models.has(id)&&[...cells.values()].some(row=>row.sop!=null))
        items.push({...committeeModelInfo(id),modelKey:id,cells:new Map(),actuals:cells});
    }
  }
  const byBrand=archiveBrandTotals(archiveContributions(models,summary_models),months);
  const modelRows=archiveWithTotals(sortedProducts(items),byBrand,months).map(({item,brand,label,cells,rowClass})=>{
    const actuals=item?item.actuals||receipts.model(item.modelKey):receipts.aggregate(brand);
    const metric=item?.actuals?'入库量':columns[0].actual?'入库/计委':'计委量';
    return archiveMetricRows(item?archiveLabel(item.name):label,columns,item?.cells||cells,[['sop',metric]],{
      committee:true,rowClass,modelKey:item?.modelKey,receipts:actuals
    });
  }).join('');
  const table=archiveSheet('计委车型总量',columns,modelRows,false);
  const versions=archiveGroups(plans,row=>row.product_id);
  const versionRows=sortedProducts(products).filter(p=>!p.read_only&&!isModelPlan(p)&&byBrand.has(p.brand)&&
    columns.some(c=>c.month&&!c.actual&&versions.get(p.id)?.get(c.month)?.sop!=null)).map(p=>
    archiveMetricRows(archiveLabel(committeeModelName(modelGroupKey(p)),p.version),columns,
      versions.get(p.id),[['sop',columns[0].actual?'入库/计划':'版本计划量']],{committee:true,receipts:receipts.version(p,modelGroupKey(p))})).join('');
  return table+(versionRows?`<details class="committee-version-detail"><summary>版本明细${combined?' · 记录 #'+esc(decision.id):''}</summary>
    ${archiveSheet('计委版本明细',columns,versionRows)}</details>`:'');
}
function filledCommitteeModels(rows){
  // Filter at model grain, after conflict detection. A recorded zero is a quantity.
  const key=row=>row.model_key||modelGroupKey(row);
  const filled=new Set(rows.filter(r=>r.sop!=null||r.conflict).map(key));
  return rows.filter(row=>filled.has(key(row)));
}
function renderCommitteeDecision(detail,selectedOnly=false,focusCell=null){
  const {decision,amounts}=detail;
  currentCommitteeDecision={...detail,selectedOnly};
  const entry=$(`[data-committee-decision="${decision.id}"]`);
  const active=selectedOnly?entry:entry?.closest('.committee-batch').querySelector('[data-committee-batch]');
  $$('.committee-batch button').forEach(button=>{
    button.classList.toggle('active',button===active);
    button.setAttribute('aria-pressed',String(button===active));
  });
  const batch=detail.batch_amounts||[];
  const recordIds=new Set(batch.map(row=>row.decision_id));
  // Quantities can belong to other records. Dates, versions and deletion stay on the selection.
  const combined=!selectedOnly&&batch.some(row=>row.decision_id!==decision.id);
  const groups=recordIds.size>1||combined?filledCommitteeModels(committeeComparisonRows(batch)):[];
  const canCompare=recordIds.size>1&&groups.length>0;
  const records=combined?[...recordIds].map(id=>id===decision.id?decision:committeeHistoryById.get(id)):[decision];
  const calendar=committeeCalendar(decision,records,combined?groups:amounts);
  const conflicts=combined?groups.filter(row=>row.conflict).length:0;
  const selected=`记录 #${esc(decision.id)}${decision.correction_status?' · '+esc(decision.correction_status):''}`;
  const editable=combined?[...recordIds].map(id=>committeeHistoryById.get(id)).find(item=>item&&canCorrectRecord(item.owner)):decision;
  const correct=editable&&(combined||amounts.length)?correctionButton(combined?'committee-batch':'committee',decision.id,editable.owner):'';
  const canDelete=access.canWrite&&access.canManageModels&&detail.delete_revision;
  $('#snapshot-detail').innerHTML=`<section class="card page-section committee-decision-detail">
    <div class="panel-head"><div><div class="committee-heading">
      <h2>${esc(committeeBatchTitle(decision))}${combined?'':' · '+selected}</h2>
      ${combined?`<span>同次 ${recordIds.size} 条有效记录 · ${calendar.models.size} 个填报车型</span>`:''}
      ${conflicts?`<span class="badge warn">${conflicts} 项冲突</span>`:''}
      ${selectedOnly&&canCompare?'<button type="button" class="button small" id="committee-selected-only">查看合集</button>':''}
      </div><p>${combined?`<strong>已选${selected}</strong> · `:''}${esc(committeeScopeName(decision)+committeeHistoryMonths(decision))} · 决议日期 ${esc(decision.meeting_date||'待补填')} · 录入 ${esc(dateText(decision.recorded_at))} · ${esc(decision.owner)}</p></div>
      <div class="toolbar"><button type="button" class="button small" id="committee-minutes" aria-haspopup="dialog">生成纪要</button>${correct}${amounts.length?button(decision.meeting_date?'修改决议日期':'补填决议日期','edit-meeting-date','small'):''}
        ${canDelete?'<button type="button" class="button small danger" id="delete-committee" aria-haspopup="dialog">删除记录</button>':''}
        ${canCompare?'<button type="button" class="button small" id="open-committee-comparison" aria-haspopup="dialog">同次计委决策核对</button>':''}
      </div></div>${committeeSheets(calendar,detail,combined)||'<div class="empty-state compact">暂无已填写的计委量</div>'}</section>`;
  const toggle=$('#committee-selected-only');
  if(toggle)toggle.onclick=()=>{
    renderCommitteeDecision(detail,false);
    $('.committee-batch .active')?.focus({preventScroll:true});
  };
  const minutesBtn=$('#committee-minutes');
  if(minutesBtn)minutesBtn.onclick=()=>openMeetingMinutes({source:'committee',detail,combined,calendar});
  if(canCompare)$('#open-committee-comparison').onclick=()=>openCommitteeComparison(decision,groups,recordIds);
  if(canDelete)$('#delete-committee').onclick=()=>confirmCommitteeDelete(detail);
  if(focusCell){
    const row=$$('[data-archive-model]').find(el=>el.dataset.archiveModel===focusCell.model_key);
    const index=calendar.columns.findIndex(c=>c.month===focusCell.month);
    if(row&&index>=0)row.cells[index+2].scrollIntoView({block:'center',inline:'end'});
  }
}
function confirmCommitteeDelete({decision,delete_revision}){
  if(!access.canWrite||!access.canManageModels)return;
  const id=decision.id;
  openDialog(`<form id="committee-delete-form">
    <h2>永久删除计委记录 #${esc(id)}？</h2>
    <p class="subtitle">${esc(committeeBatchTitle(decision))} · 决议日 ${esc(decision.meeting_date||'待补填')}<br>
      ${esc(committeeScopeName(decision)+committeeHistoryMonths(decision))} · ${esc(decision.model_count)} 个车型<br>
      ${esc(decision.owner)} · 录入 ${esc(dateText(decision.recorded_at))}</p>
    <p>仅删除这条记录，保留同次会议的其他记录和 SOP 计划。<strong>删除后无法恢复。</strong></p>
    <div class="inline-error" role="alert"></div>
    <div class="dialog-actions"><button type="button" class="button" data-close autofocus>取消</button>
      <button type="submit" class="button danger">永久删除</button></div>
  </form>`);
  const form=$('#committee-delete-form'),submit=$('button[type="submit"]',form),dialog=$('#edit-dialog');
  form.onsubmit=async event=>{
    event.preventDefault();
    if(submit.disabled||!access.canWrite||!access.canManageModels)return;
    submit.disabled=true;
    submit.textContent='正在删除…';
    const preventCancel=event=>event.preventDefault();
    dialog.addEventListener('cancel',preventCancel);
    $$('[data-close]',dialog).forEach(button=>button.disabled=true);
    try{
      await api('/api/committee-decisions/delete',{id,revision:delete_revision});
    }catch(error){
      if(!form.isConnected||!dialog.open)return toast(error.message,true);
      $('.inline-error',form).textContent=error.data?.conflicts?.[0]?.message||error.message;
      submit.disabled=!access.canWrite||[400,403,409].includes(error.status);
      submit.textContent='永久删除';
      return;
    }finally{
      dialog.removeEventListener('cancel',preventCancel);
      $$('[data-close]',dialog).forEach(button=>button.disabled=false);
    }
    if(form.isConnected&&dialog.open)closeDialog();
    if(currentCommitteeDecision?.decision.id===id){
      currentCommitteeDecision=null;
      $('#snapshot-detail')?.replaceChildren();
    }
    try{
      notifyCommitteeUpdate();
      await load(false);
      if(page==='history')await historyPage(null,decision);
      toast(`已永久删除计委记录 #${id}`);
    }catch{
      toast(`计委记录 #${id} 已删除，刷新失败，请重新加载页面。`,true);
    }
  };
}
function editMeetingDate(){
  const decision=currentCommitteeDecision.decision;
  openDialog(`<form id="meeting-date-form"><h2>实际决议日期</h2><div class="form-grid">
    <label class="field">决议日期<input name="meeting_date" type="date" value="${esc(decision.meeting_date||'')}" max="${esc(decision.recorded_at.slice(0,10))}" required></label>
    <label class="field">维护人<input name="owner" value="${esc(access.user||owner)}" ${hasTrustedOperator()?'readonly':''} required></label>
    </div><div class="inline-error" role="alert"></div><div class="dialog-actions">${button('取消','close-dialog')}<button type="submit" class="button primary">保存日期</button></div></form>`);
  const form=$('#meeting-date-form');
  form.onsubmit=async event=>{
    event.preventDefault();
    const save=$('button[type="submit"]',form);save.disabled=true;
    try{
      const detail=await api('/api/committee-decisions/meeting-date',{
        id:decision.id,date_revision:decision.date_revision,meeting_date:form.elements.meeting_date.value,owner:form.elements.owner.value.trim()
      });
      if(form.isConnected&&$('#edit-dialog').open)closeDialog();
      notifyCommitteeUpdate();
      currentCommitteeDecision={...detail,selectedOnly:currentCommitteeDecision?.selectedOnly};await load();toast('决议日期已保存');
    }catch(err){
      if(!form.isConnected||!$('#edit-dialog').open)return toast(err.message,true);
      $('.inline-error',form).textContent=err.message;
      save.disabled=!access.canWrite;
    }
  };
}
function openSnapshotComparison() {
  if(snapshotList.length<2)return;
  const index=snapshotList.findIndex(s=>s.id===currentSnapshot?.snapshot?.id);
  const newerIndex=Math.max(0,Math.min(index,snapshotList.length-2));
  const options=selected=>snapshotList.map(s=>opt(String(s.id),`#${s.id} · ${s.label||s.business_date} · ${dateText(s.cutoff_at)}`,String(selected))).join('');
  openDialog(`<section id="snapshot-comparison"><h2>比较快照</h2>
    <div class="form-grid"><label class="field">基准快照<select id="snapshot-left">${options(snapshotList[newerIndex+1].id)}</select></label>
    <label class="field">对比快照<select id="snapshot-right">${options(snapshotList[newerIndex].id)}</select></label></div>
    <div class="dialog-actions"><button type="button" class="button" id="swap-snapshots">互换快照</button>${button('查看变化','compare-snapshots','primary')}</div>
    <div id="comparison-result" aria-live="polite"></div></section>`);
  const left=$('#snapshot-left'),right=$('#snapshot-right');
  const refresh=()=>{
    $('#comparison-result').innerHTML='';
    $('[data-action="compare-snapshots"]').disabled=left.value===right.value;
  };
  left.onchange=right.onchange=refresh;
  $('#swap-snapshots').onclick=()=>{
    [left.value,right.value]=[right.value,left.value];
    refresh();
  };
}
async function historyPage(saved=null,deleted=null) {
  if(page!=='history')return;
  const request=++activeRequest;
  const app=$('#app');
  if(!$('.history-archive',app))app.innerHTML='<div class="loading-state" role="status">正在读取快照…</div>';
  let archive,backups,committees;
  try{
    [archive,committees]=await Promise.all([
      api('/api/snapshots'),state.committee?api('/api/committee-decisions'):{items:[]},
    ]);
    backups=archive.backups??await api('/api/backups/status');
  }catch(error){
    if(page==='history'&&request===activeRequest)app.innerHTML=`<div class="empty-state" role="alert">${esc(error.message)}</div>`;
    return;
  }
  if(page!=='history'||request!==activeRequest)return;
  snapshotList=[...archive.items].sort((a,b)=>String(b.cutoff_at).localeCompare(String(a.cutoff_at))||b.id-a.id);
  if(saved||pendingCommitteeEntry){
    historyFilterQuery='';
    historyFilterLevel='';
  }
  if(saved){
    currentSnapshot=saved;
    currentCommitteeDecision=null;
  }
  committeeHistoryById=new Map(committees.items.map(item=>[item.id,item]));
  if(saved||deleted||currentCommitteeDecision)pendingCommitteeEntry=null;
  const entry=pendingCommitteeEntry;
  const selectedDecision=committeeHistoryById.get(currentCommitteeDecision?.decision.id??entry?.id);
  if(!selectedDecision)pendingCommitteeEntry=null;
  const sibling=deleted&&committees.items.find(item=>committeeBatchTitle(item)===committeeBatchTitle(deleted));
  const decisionId=selectedDecision?.id??sibling?.id??(deleted||!snapshotList.length?committees.items[0]?.id:null);
  const snapshotId=decisionId==null?(snapshotList.find(item=>item.id===currentSnapshot?.snapshot.id)??snapshotList[0])?.id:null;
  const rows=snapshotList.map(s=>{
    const title=s.label||s.business_date;
    const kind=s.kind==='sunday'?'周日快照':s.kind==='daily'?'每日快照':s.kind==='backfill'?'历史补录':'手动快照';
    const backup=snapshotBackupLabel(s.excel_backup);
    const meta=`${dateText(s.cutoff_at)} · ${s.plan_count??0} 条计划 · ${backup}`;
    const search=[`#${s.id}`,s.label,s.business_date,kind,meta].filter(Boolean).join(' ');
    return `<button type="button" class="snapshot-item${s.id===snapshotId?' active':''}" data-snapshot="${esc(s.id)}" data-search="${esc(search)}">
    <div><strong title="${esc(title)}">${esc(title)}</strong><span class="badge ${s.kind==='manual'?'good':'neutral'}">${kind}</span></div>
    <small title="${esc(meta)}">${esc(meta)}</small></button>`;
  }).join('');
  const backupWarning=backups.failed?`<p class="history-backup-warning" role="status">${backups.failed} 份 Excel 备份异常${backups.last_error?' · '+esc(backups.last_error):''}</p>`:'';
  const hasCommittee=committees.items.length>0;
  const hasFilter=Boolean(rows||hasCommittee);
  const backupTitle=`${backups.directory} · 永久归档全部快照，共 ${backups.total} 份，已备份 ${backups.ready} 份`;
  const levelOptions=[['','全部级别'],['1','一级计委'],['2','二级计委'],['3','三级计委']].map(([v,l])=>opt(v,l,historyFilterLevel)).join('');
  $('#page-tools').innerHTML=`
    <span class="history-backups" title="${esc(backupTitle)}">Excel备份 ${backups.ready}/${backups.total}${backups.pending?` · ${backups.pending} 份待完成`:''}
      ${button('<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 8a9 9 0 1 0 1 7M20 3v6h-6"/></svg>','refresh-backups','small','aria-label="刷新备份状态" title="刷新备份状态"')}</span>
    ${hasCommittee?`<label class="field inline-field history-level-filter"><select id="history-level-filter" aria-label="筛选计委级别">${levelOptions}</select></label>`:''}
    ${hasFilter?`<label class="field inline-field snapshot-filter"><input id="snapshot-filter" type="search" value="${esc(historyFilterQuery)}" placeholder="筛选计委记录或快照" aria-label="筛选计委记录或快照" title="支持空格分隔多关键词，按品牌、车型、计委级别、日期、维护人或快照名筛选"></label>`:''}
    <div class="toolbar">${button('保存临时计划快照','create-snapshot','primary small')}</div>`;
  $('#app').innerHTML=pageHeading('history')+`<section class="history-archive" aria-label="快照档案">${backupWarning}
    <div class="history-archive-body"><div class="history-archive-nav">
    ${committeeHistory(committees.items,committees.filled_model_counts)}
    <section class="card" aria-label="快照列表">
      <div class="panel-head"><h2>计划快照</h2><span class="history-filter-count" id="snapshot-filter-count" hidden></span><button type="button" class="button small" id="open-snapshot-comparison" aria-haspopup="dialog"${snapshotList.length<2?' disabled title="至少需要两份快照"':''}>比较快照</button></div>
      ${rows?`<div class="snapshot-list">${rows}<div class="empty-state compact filter-empty" id="snapshot-filter-empty" hidden>无匹配的计划快照</div></div>`:'<div class="empty-state compact">暂无快照</div>'}
    </section></div><section id="snapshot-detail" aria-label="所选记录明细"></section></div></section>`;
  $('#open-snapshot-comparison').onclick=openSnapshotComparison;
  const filterInput=$('#snapshot-filter'), levelSelect=$('#history-level-filter');
  const applyHistoryFilter=()=>{
    historyFilterQuery=filterInput?.value||'';
    historyFilterLevel=levelSelect?.value||'';
    const tokens=historyFilterQuery.trim().toLowerCase().split(/[\s·]+/).filter(Boolean);
    const matches=(el,queryTokens)=>{
      if(!queryTokens.length)return true;
      const text=(el.dataset.search||el.textContent||'').toLowerCase();
      return queryTokens.every(token=>text.includes(token));
    };
    const committeeItems=$$('[data-committee-decision]');
    let visibleCommittees=0;
    for(const item of committeeItems){
      const levelOk=!historyFilterLevel||item.dataset.committeeLevel===historyFilterLevel;
      const show=levelOk&&matches(item,tokens);
      item.hidden=!show;
      if(show)visibleCommittees++;
    }
    for(const batch of $$('.committee-batch')){
      batch.hidden=!$$('[data-committee-decision]:not([hidden])',batch).length;
    }
    const committeeCount=$('#committee-filter-count'), committeeEmpty=$('#committee-filter-empty');
    const filteringCommittee=Boolean(tokens.length||historyFilterLevel);
    if(committeeCount){
      committeeCount.hidden=!filteringCommittee;
      committeeCount.textContent=`${visibleCommittees}/${committeeItems.length}`;
    }
    if(committeeEmpty)committeeEmpty.hidden=committeeItems.length===0||visibleCommittees>0;
    const snapshotItems=$$('[data-snapshot]');
    let visibleSnapshots=0;
    for(const item of snapshotItems){
      const show=matches(item,tokens);
      item.hidden=!show;
      if(show)visibleSnapshots++;
    }
    const snapshotCount=$('#snapshot-filter-count'), snapshotEmpty=$('#snapshot-filter-empty');
    if(snapshotCount){
      snapshotCount.hidden=!tokens.length;
      snapshotCount.textContent=`${visibleSnapshots}/${snapshotItems.length}`;
    }
    if(snapshotEmpty)snapshotEmpty.hidden=snapshotItems.length===0||visibleSnapshots>0;
  };
  if(filterInput)filterInput.oninput=applyHistoryFilter;
  if(levelSelect)levelSelect.onchange=applyHistoryFilter;
  if(hasFilter)applyHistoryFilter();
  if(decisionId==null)currentCommitteeDecision=null;
  const previous=currentSnapshot?.snapshot;
  if(snapshotId!=null&&snapshotId===previous?.id){
    const latest=snapshotList.find(item=>item.id===snapshotId);
    if(latest.plan_revision===previous.plan_revision&&latest.correction_revision===previous.correction_revision){
      renderSnapshot(currentSnapshot);return;
    }
  }
  currentSnapshot=null;
  if(snapshotId==null&&decisionId==null)return;
  const detailHost=$('#snapshot-detail');
  detailHost.innerHTML='<div class="loading-state compact" role="status"><span class="loading-spinner" aria-hidden="true"></span><span>正在读取记录明细…</span></div>';
  try{
    const detail=await api(decisionId==null?`/api/snapshots/${snapshotId}?view=plans`:`/api/committee-decisions/${decisionId}`);
    if(page!=='history'||request!==activeRequest)return;
    if(decisionId==null){currentSnapshot=detail;renderSnapshot(detail);}
    else{
      const selectedOnly=currentCommitteeDecision?.decision.id===decisionId&&currentCommitteeDecision.selectedOnly;
      pendingCommitteeEntry=null;
      const savedEntry=decisionId===entry?.id;
      renderCommitteeDecision(detail,selectedOnly,savedEntry?entry.cell:null);
      if(savedEntry)$('.committee-batch .active')?.scrollIntoView({block:'nearest'});
    }
  }catch(error){
    if(page==='history'&&request===activeRequest)detailHost.innerHTML=`<div class="empty-state compact" role="alert">${esc(error.message)}</div>`;
  }
}
const snapshotRowLoaders=new WeakMap();
function finishSnapshotRows(){
  snapshotRowLoaders.get($('#snapshot-detail .plan-table'))?.();
}
function renderSnapshot(detail) {
  const snapshot=detail.snapshot, meta=detail.meta||snapshot.meta||{};
  const {months,products,groups}=snapshotMatrix(detail);
  const columns=archiveColumns(months,(snapshot.business_date||snapshot.cutoff_at||'').slice(0,7),'快照月');
  const scope=detail.receipt_scope||{};
  const entries=products.map(p=>scope[p.id]).filter(Boolean);
  const summaries=Object.fromEntries(entries.filter(p=>p.summary_generation).map(p=>[p.summary_generation,p.model_key]));
  const receipts=archiveReceipts(columns,entries.map(p=>p.model_key),summaries);
  const lines=archiveWithTotals(products,archiveGroups(detail.brand_totals||[],row=>row.brand),months);
  const infoFields=[['owner','维护人'],['reason','调整原因'],['notes','调整说明']];
  const hasInfo=detail.plans?.some(row=>infoFields.some(([field])=>row[field]));
  const rowHtml=({item:product,brand,cells,label,rowClass})=>{
    let actuals=receipts.aggregate(brand);
    if(product){
      const entry=scope[product.id];
      actuals=entry?.is_model?receipts.model(entry.model_key):receipts.version(product,entry?.model_key);
      cells=groups.get(product.id)||new Map();
      label=archiveLabel([product.brand,product.model].filter(Boolean).join(' · '),product.version||product.id);
    }
    const values=[...cells.values()];
    const metrics=[['sop','SOP计划量']];
    if(values.some(row=>row.forecast!=null))metrics.push(['forecast','预测销量']);
    if(values.some(row=>row.actual_receipt!=null))metrics.push(['actual_receipt','实际入库量']);
    return archiveMetricRows(label,columns,cells,metrics,{
      rowClass,receipts:actuals,infoFields:product?infoFields.filter(([field])=>values.some(row=>row[field])):[]
    });
  };
  const batchSize=32;
  const rows=lines.slice(0,batchSize).map(rowHtml).join('');
  const through=meta.data_through_label||meta.data_through;
  const salesDate=meta.sales_available_at_cutoff===false?'截点时暂无销量参考数据':
    through?`销量参考数据截至 ${through}`:'销量参考数据截止时间未记录';
  $('#snapshot-detail').innerHTML=`<div class="card page-section"><div class="panel-head"><div>
    <h2>${esc(snapshot.label||snapshot.business_date)} · 快照明细</h2>
    <p>截点 ${dateText(snapshot.cutoff_at)} · 实际生成 ${dateText(snapshot.created_at)} · 历史只读</p></div>
    <div class="toolbar">${hasInfo?'<button type="button" id="snapshot-info" class="button small lock-toggle" aria-pressed="false">维护信息</button>':''}
    ${button('下载Excel备份','export-snapshot','small')}</div></div>
    ${rows?archiveSheet('快照计划明细',columns,rows):'<div class="empty-state">此截点暂无计划明细</div>'}
    <div class="table-footer">${esc(salesDate)}</div></div>`;
  if(hasInfo){
    const toggle=$('#snapshot-info');
    toggle.onclick=()=>toggle.setAttribute('aria-pressed',String(toggle.getAttribute('aria-pressed')!=='true'));
  }
  if(lines.length<=batchSize)return;
  // Only extend the visible snapshot. Detached tables take their listeners with them.
  const table=$('#snapshot-detail .plan-table');
  const scroller=table.closest('.table-scroll');
  let offset=batchSize;
  // A tall or maximized window can fit the entire first batch without a scrollbar.
  const resize=typeof ResizeObserver==='function'?new ResizeObserver(()=>{
    while(offset<lines.length&&scroller.clientHeight>0&&scroller.scrollHeight<=scroller.clientHeight){
      append(batchSize);
    }
  }):null;
  function append(count){
    table.insertAdjacentHTML('beforeend',lines.slice(offset,offset+count).map(rowHtml).join(''));
    offset+=count;
    if(offset>=lines.length){
      resize?.disconnect();
      scroller.removeEventListener('scroll',loadMore);
      snapshotRowLoaders.delete(table);
    }
  }
  function loadMore(){
    // Subtotals share batches with products. Keep a screenful ahead even on a tall display.
    while(offset<lines.length&&scroller.scrollHeight-scroller.scrollTop<=scroller.clientHeight*2)append(batchSize);
  }
  snapshotRowLoaders.set(table,()=>append(lines.length-offset));
  scroller.addEventListener('scroll',loadMore,{passive:true});
  resize?.observe(scroller);
}
function snapshotProducts(d) {
  const prods=[...(d.products||[])],ids=new Set(prods.map(p=>p.id));
  for(const plan of d.plans||[])if(!ids.has(plan.product_id)){
    prods.push({id:plan.product_id,brand:'未归类',model:'历史版本',version:plan.product_id});ids.add(plan.product_id);
  }
  return sortedProducts(prods);
}
function snapshotMatrix(d) {
  const sparse=d.snapshot?.kind==='backfill',plans=d.plans||[];
  const calendar=sparse?[]:(d.meta?.months||d.snapshot?.meta?.months||[]);
  const months=[...new Set([...calendar,...plans.map(row=>row.month)])].sort();
  const groups=archiveGroups(plans,row=>row.product_id);
  const products=months.length?snapshotProducts(d).filter(p=>!sparse||groups.has(p.id)):[];
  return {months,products,groups};
}
async function compareSnapshots() {
  const left=$('#snapshot-left').value,right=$('#snapshot-right').value;
  if(!left||!right||left===right)return toast('请选择两份不同的快照',true);
  const result=$('#comparison-result');
  const response=await api(`/api/compare?left=${encodeURIComponent(left)}&right=${encodeURIComponent(right)}`);
  if(!result.isConnected||!$('#edit-dialog').open||$('#snapshot-left').value!==left||$('#snapshot-right').value!==right)return;
  const fields={forecast:'计划代表预测销量',sop:'SOP计划量',actual_receipt:'实际入库量',owner:'维护人',reason:'调整原因',notes:'调整说明'};
  const display=(field,value)=>{
    if(field==='actual_receipt')return value==null?'—':fmt(value);
    if(field==='forecast'||field==='sop')return value==null?'待维护':fmt(value);
    return esc(value||'—');
  };
  if(!response.items.length){
    result.innerHTML='<div class="empty-state compact">两份快照的计划数量、入库量、维护人、调整原因和说明均相同。</div>';
    return;
  }
  const months=[...new Set(response.items.map(item=>item.month))].sort();
  result.innerHTML=`<div class="panel-head"><strong id="comparison-count"></strong>
    <label class="field inline-field">目标月<select id="comparison-month">${opt('','全部月份','')}${months.map(m=>opt(m,m,'')).join('')}</select></label></div>
    <div class="table-scroll" tabindex="0" aria-label="计划变化"><table class="detail-table"><thead><tr><th>车型 / 版本 · 月份</th><th>变更字段</th><th>基准值</th><th>对比值</th><th class="number">增减（台）</th></tr></thead><tbody></tbody></table></div>`;
  const month=$('#comparison-month',result);
  const renderItem=item=>{
    const names=[...new Set([item.label_before,item.label_after].filter(Boolean))];
    const name=names.join(' → ')||item.product_id;
    return item.changed_fields.map((field,i)=>{
      const before=item[field+'_before'],after=item[field+'_after'];
      const delta=Number.isFinite(before)&&Number.isFinite(after)?adjustmentSigned(after-before):'—';
      return `<tr>${i===0?`<td rowspan="${item.changed_fields.length}">${esc(name)}<small>${esc(item.month)}</small></td>`:''}
        <td>${fields[field]}</td><td>${display(field,before)}</td><td>${display(field,after)}</td><td class="number">${delta}</td></tr>`;
    }).join('');
  };
  const renderChanges=()=>{
    const items=response.items.filter(item=>!month.value||item.month===month.value);
    $('#comparison-count',result).textContent=`${items.length} 条计划有变化`;
    $('tbody',result).innerHTML=items.map(renderItem).join('');
    $('.table-scroll',result).scrollTop=0;
  };
  month.onchange=renderChanges;
  renderChanges();
}
