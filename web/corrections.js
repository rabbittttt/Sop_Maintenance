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
  const data=await api(`/api/corrections?kind=${kind}&id=${id}`);
  if(origin!==page||$('#edit-dialog').open)return;
  const title=kind==='committee'?'计委记录':'SOP计划记录';
  openDialog(`<form id="correction-form">
    <h2>${title} #${id}</h2>
    <div class="fix-meta">${esc(data.day)} · ${esc(data.owner)}</div>
    <div class="fix-actions">
      <label><input type="radio" name="mode" value="edit" checked>修改数量</label>
      <label><input type="radio" name="mode" value="void">作废明细</label>
      <input type="search" name="filter" placeholder="车型 / 版本 / 月份" aria-label="筛选明细">
    </div>
    <div class="table-scroll"><table class="detail-table">
      <thead><tr><th>品牌 / 车型 / 版本</th><th>月份</th><th>原数量</th>
        <th><span class="fix-edit">新数量</span><label class="fix-void"><input type="checkbox" name="all">全选</label></th></tr></thead>
      <tbody>${data.cells.map((c,i)=>`<tr>
        <td>${esc(c.label)}</td><td>${esc(c.month)}</td><td>${c.sop==null?'—':fmt(c.sop)}</td>
        <td><input class="fix-edit" data-qty="${i}" inputmode="numeric" type="text" maxlength="13"
             aria-label="${esc(c.label)} ${esc(c.month)} 新数量" value="${c.sop??''}">
          <input class="fix-void" type="checkbox" aria-label="作废 ${esc(c.label)} ${esc(c.month)}"></td></tr>`).join('')}
      </tbody></table></div>
    <label class="field">原因<input name="reason" required maxlength="500" autocomplete="off"></label>
    <div class="inline-error" role="alert"></div>
    <div class="dialog-actions"><span class="fix-count" aria-live="polite"></span>
      ${button('取消','close-dialog')}<button class="button primary" type="submit" disabled>保存修改</button></div>
  </form>`);
  const form=$('#correction-form'), fields=form.elements, error=$('.inline-error',form);
  const submit=$('[type=submit]',form);
  const rows=$$('tbody tr',form).map((tr,index)=>({tr,index,qty:$('[data-qty]',tr),box:$('.fix-void',tr)}));
  let changes=[],action,invalid;
  const refresh=()=>{
    action=fields.mode.value;
    const removing=action==='void', query=fields.filter.value.trim().toLowerCase();
    form.classList.toggle('voiding',removing);
    changes=[];invalid=false;
    let visible=0,checked=0,hidden=0;
    for(const {tr,index,qty,box} of rows){
      const cell=data.cells[index], value=qty.value.trim();
      tr.hidden=!(cell.label+' '+cell.month).toLowerCase().includes(query);
      if(!tr.hidden){visible++;if(box.checked)checked++;}
      const altered=removing?box.checked:value!==String(cell.sop??'');
      const bad=altered&&!removing&&(!/^\d+$/.test(value)||Number(value)>1e12);
      qty.setAttribute('aria-invalid',String(bad));
      invalid ||= bad;
      if(altered){
        if(tr.hidden)hidden++;
        changes.push(removing?{index}:{index,sop:Number(value)});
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
    if(!window.confirm(`确认${verb} ${changes.length} 项？仅在车型一致时同步对应日期的 SOP 计划和关联记录。`))return;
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
    const warning=saved.identity_skipped?`，因车型标识变化，有 ${saved.identity_skipped} 项未同步到 SOP 计划`:'';
    try{await load();toast(`已${verb} ${changes.length} 项${warning}`,!!warning);}
    catch{toast(`已保存更正${warning}，请刷新数据`,true);}
  };
}
