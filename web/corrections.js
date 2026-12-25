function canCorrectRecord(recordOwner) {
  return access.canWrite && (access.canManageModels || (!!access.user &&
    access.user.toLowerCase()===String(recordOwner||'').toLowerCase()));
}

function correctionButton(kind,id,recordOwner,cls='small') {
  if(!id||!canCorrectRecord(recordOwner))return '';
  return button('修改 / 作废','correct-record',cls,`data-kind="${kind}" data-record="${id}"`);
}

async function openCorrection(el) {
  const kind=el.dataset.kind, id=Number(el.dataset.record), origin=page;
  const batch=kind==='committee-batch';
  const data=await api(`/api/corrections?kind=${kind}&id=${id}`);
  if(origin!==page||$('#edit-dialog').open||!el.isConnected)return;
  const title=batch?committeeBatchTitle(currentCommitteeDecision.decision):`${kind==='committee'?'计委记录':'SOP计划记录'} #${id}`;
  const canVoid=!batch||data.editable_ids.includes(id);
  const cells=data.cells.map((cell,index)=>({...cell,index}));
  if(batch){
    for(const cell of cells){
      const model=committeeModelInfo(cell.model_key);
      cell.brand=model.brand;
      cell.label=model.name;
    }
    cells.sort((a,b)=>compareBrands(a.brand,b.brand));
  }
  const editable=cells.filter(c=>!batch||data.editable_ids.includes(c.decision_id));
  openDialog(`<form id="correction-form">
    <h2>${esc(title)}</h2>
    <div class="fix-meta">${batch?`已选记录 #${id} · 可修改 ${data.editable_ids.length} 条记录`:`${esc(data.day)} · ${esc(data.owner)}`}</div>
    <div class="fix-actions">
      <label><input type="radio" name="mode" value="edit" checked>修改数量</label>
      <label ${canVoid?'':'hidden'}><input type="radio" name="mode" value="void">${batch?'作废记录 #'+id+' 的明细':'作废明细'}</label>
      <input type="search" name="filter" placeholder="车型 / 版本 / 月份" aria-label="筛选明细">
    </div>
    <div class="table-scroll"><table class="detail-table">
      <thead><tr><th>品牌 / 车型 / 版本</th><th>月份</th><th>原数量</th>
        <th><span class="fix-edit">新数量</span><label class="fix-void"><input type="checkbox" name="all">全选</label></th></tr></thead>
      <tbody>${editable.map(c=>`<tr>
        <td>${esc(c.label)}${batch?` <small class="fix-meta">#${c.decision_id}</small>`:''}</td><td>${esc(c.month)}</td><td>${c.sop==null?'—':fmt(c.sop)}</td>
        <td><input class="fix-edit" data-qty="${c.index}" inputmode="numeric" type="text" maxlength="13"
             aria-label="${esc(c.label)} ${batch?'#'+c.decision_id+' ':''}${esc(c.month)} 新数量" value="${c.sop??''}">
          <input class="fix-void" type="checkbox" aria-label="作废 ${esc(c.label)} ${esc(c.month)}"></td></tr>`).join('')}
      </tbody></table></div>
    <label class="field">原因<input name="reason" required maxlength="500" autocomplete="off"></label>
    <div class="inline-error" role="alert"></div>
    <div class="dialog-actions"><span class="fix-count" aria-live="polite"></span>
      ${button('取消','close-dialog')}<button class="button primary" type="submit" disabled>保存修改</button></div>
  </form>`);
  const form=$('#correction-form'), fields=form.elements, error=$('.inline-error',form);
  const submit=$('[type=submit]',form);
  const rows=$$('tbody tr',form).map((tr,i)=>({tr,cell:editable[i],qty:$('[data-qty]',tr),box:$('.fix-void',tr)}));
  let changes=[],action,invalid;
  const refresh=()=>{
    action=fields.mode.value;
    const removing=action==='void', query=fields.filter.value.trim().toLowerCase();
    form.classList.toggle('voiding',removing);
    changes=[];invalid=false;
    let visible=0,checked=0,hidden=0;
    for(const {tr,cell,qty,box} of rows){
      const {index,decision_id,model_key,month}=cell, value=qty.value.trim();
      const excluded=batch&&(removing?decision_id!==id:cell.supplemented);
      tr.hidden=excluded||!(cell.label+' '+month+(batch?' #'+decision_id:'')).toLowerCase().includes(query);
      if(excluded)continue;
      if(!tr.hidden){visible++;if(box.checked)checked++;}
      const altered=removing?box.checked:value!==String(cell.sop??'');
      const bad=altered&&!removing&&(!/^\d+$/.test(value)||Number(value)>1e12);
      qty.setAttribute('aria-invalid',String(bad));
      invalid ||= bad;
      if(altered){
        if(tr.hidden)hidden++;
        const source=batch?{index,decision_id,model_key,month}:{index};
        changes.push(removing?source:{...source,sop:Number(value)});
      }
    }
    fields.all.checked=!!visible&&visible===checked;
    fields.all.indeterminate=checked>0&&checked!==visible;
    $('.fix-count',form).textContent=`${removing?'已选':'修改'} ${changes.length} 项${hidden?'（含未显示 '+hidden+' 项）':''}`;
    submit.textContent=removing?'作废所选':'保存修改';
    submit.disabled=invalid||!changes.length||!fields.reason.value.trim();
    error.textContent=invalid?'新数量须为非负整数。':'';
  };
  form.oninput=e=>{
    if(e.target===fields.all)for(const {tr,box} of rows)if(!tr.hidden)box.checked=fields.all.checked;
    refresh();
  };
  refresh();
  form.onsubmit=async e=>{
    e.preventDefault();
    if(submit.disabled||form.dataset.saving)return;
    const verb=action==='void'?'作废':'修改';
    const records=batch?'记录 #'+[...new Set(changes.map(c=>c.decision_id))].join('、#')+' 的':'';
    if(!window.confirm(`确认${verb}${records} ${changes.length} 项？仅在车型一致时同步对应日期的 SOP 计划和关联记录。`))return;
    form.dataset.saving='true';
    const body={kind,id,action,base_revision:data.base_revision,reason:fields.reason.value.trim(),changes};
    for(const input of fields)input.disabled=true;
    let saved;
    try{
      saved=await api('/api/corrections',body);
    }catch(err){
      delete form.dataset.saving;
      for(const input of fields)input.disabled=false;
      error.textContent=err.message;
      return;
    }
    if(form.isConnected&&$('#edit-dialog').open)closeDialog();
    if(batch&&action==='edit')rememberCommitteeEntry({decision_id:id},changes);
    else if(kind==='committee'||kind==='committee-batch')notifyCommitteeUpdate();
    const warning=saved.identity_skipped?`，因车型标识变化，有 ${saved.identity_skipped} 项未同步到 SOP 计划`:'';
    try{await load();toast(`已${verb} ${changes.length} 项${warning}`,!!warning);}
    catch{toast(`已保存更正${warning}，请刷新数据`,true);}
  };
}
