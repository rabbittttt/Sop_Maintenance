import {loadWorkbookParser,readWorkbook} from './reconcile_ingest/index.mjs?v=history-entry-1';

const metrics={sop:'SOP计划量',committee:'计委决策量',receipt:'实际入库量'};
const statuses = {待结算:'pending',已结算:'settled',已更正:'corrected'};
const sources = ['SP','IoC'];
const clean = value => String(value ?? '').trim();
const headers = kind => ['品牌','车型','月份',metrics[kind],'所属汇总代际'];

export function importRows(sheets, models, kind='receipt') {
  const result = [], seen = new Set(), metric = metrics[kind];
  for (const sheet of sheets) {
    if (!sheet.rows.length || sheet.rows.every(row=>row.every(v=>!clean(v)))) continue;
    if (sheet.formulaCells?.length) throw new Error(`${sheet.name}!${sheet.formulaCells[0]} 含公式，请粘贴为数值`);
    const names = sheet.rows[0].map(clean);
    if (kind==='receipt' && !names.includes(metric) && names.includes('实际发货量')) {
      names[names.indexOf('实际发货量')] = metric;
    }
    const required = headers(kind).slice(0,4);
    if (!required.every(name=>names.filter(n=>n===name).length===1)) {
      throw new Error(`工作表“${sheet.name}”的表头缺失或重复，需包含${required.join('、')}`);
    }
    for (const [i,row] of sheet.rows.slice(1).entries()) {
      const get = name => clean(row[names.indexOf(name)]);
      if (!get(metric)) continue;
      const fail = message => { throw new Error(`${sheet.name} 第 ${i+2} 行：${message}`); };
      const choices = models.filter(p=>p.brand===get('品牌') && p.model===get('车型') &&
        (!get('所属汇总代际') || (p.parent_generation || '—')===get('所属汇总代际')));
      if (choices.length!==1) fail('车型年款未找到或不唯一');
      const month = get('月份').replace(/-01$/, '');
      if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) fail('月份需为 YYYY-MM');
      const raw = row[names.indexOf(metric)];
      // Excel can store a typed integer a few floating-point steps off its display value.
      const nearInteger = typeof raw==='number' && raw>=0 &&
        Math.abs(raw-Math.round(raw))<=Math.min(1e-7,Math.abs(raw)*Number.EPSILON*8);
      const qty = nearInteger ? String(Math.round(raw)) : get(metric);
      if (!/^\d+$/.test(qty) || Number(qty)>1e12) fail(`${metric}需为非负整数且不超过一万亿`);
      const key = JSON.stringify([choices[0].key,month]);
      if (seen.has(key)) fail('车型和月份重复');
      seen.add(key);
      result.push({model_key:choices[0].key, month, quantity:Number(qty)});
    }
  }
  if (!result.length) throw new Error(`表格中没有填写${metric}`);
  return result;
}

async function template(kind,models,month) {
  await loadWorkbookParser();
  const {utils,writeFile}=globalThis.XLSX;
  const book=utils.book_new(), sheet=utils.aoa_to_sheet([headers(kind),
    ...models.map(p=>[p.brand,p.model,month,'',p.parent_generation||'—'])]);
  sheet['!cols']=[12,32,15,18,34].map(wch=>({wch}));
  utils.book_append_sheet(book,sheet,metrics[kind]);
  writeFile(book,`${metrics[kind]}补录模板.xlsx`);
}

export function openReceiptEditor({models,records,initial,month,owner,esc,opt,openDialog,save,today,requestId,canWrite,identified}) {
  const baseline = new Map(records.map(r=>[JSON.stringify([r.model_key,r.month]),r]));
  const labels = new Map(models.map(p=>[p.key,[p.brand,p.model,p.parent_generation].filter(Boolean).join(' · ')]));
  const modelOptions=[...labels].map(([key,label])=>opt(key,label,initial)).join('');
  openDialog(`<form id="receipt-form"><h2>数据补录</h2>
    <div class="segmented entry-tabs" role="group" aria-label="补录类型">${Object.entries(metrics).map(([id,title])=>
      `<button type="button" data-kind="${id}" aria-pressed="${id==='receipt'}">${title}</button>`).join('')}</div>
    <div class="form-grid">
      <label class="field" data-for="sop">版本日期<input id="receipt-date" type="date" required max="${esc(today)}"></label>
      <label class="field" data-for="sop">版本名称<input id="receipt-label" maxlength="100"></label>
      <label class="field" data-for="committee">计委级别<select id="receipt-level" required><option value="">选择级别</option>
        ${['一级计委','二级计委','三级计委'].map((l,i)=>opt(String(i+1),l)).join('')}</select></label>
      <label class="field" data-for="committee">实际决议日期<input type="date" id="receipt-day" required max="${esc(today)}"></label>
      <label class="field" data-for="committee">决策期次<input type="month" id="receipt-period" required max="${esc(today.slice(0,7))}"></label>
      <label class="field" data-for="committee">会议次数<input id="receipt-number" type="number" min="1" step="1" required value="1"></label>
      <label class="field full" data-manual>车型<select id="receipt-product">${modelOptions}</select></label>
      <label class="field" data-manual>目标月份<input id="receipt-month" type="month" value="${esc(month)}" required></label>
      <label class="field" data-manual><span id="receipt-metric"></span><input id="receipt-quantity" type="number" min="0" max="1000000000000" step="1" required></label>
      <label class="field" data-for="receipt">来源<select id="receipt-source">${sources.map(s=>opt(s,s,'SP')).join('')}</select></label>
      <label class="field" data-for="receipt">结算状态<select id="receipt-status">${Object.entries(statuses).map(([label,value])=>opt(value,label,'settled')).join('')}</select></label>
      <label class="field" data-for="receipt">实绩批次<input id="receipt-batch" required maxlength="100"></label>
      <label class="field" ${identified?'hidden':''}>维护人<input id="receipt-owner" ${identified?'':'required'} value="${esc(owner)}" maxlength="100"></label>
      <div class="field full"><div class="entry-file-head"><label for="receipt-file">批量导入</label>
        <button type="button" class="text-button" id="receipt-template">下载导入模板</button></div>
        <input id="receipt-file" type="file" accept=".xlsx,.xls,.csv"></div>
    </div>
    <div id="receipt-count" role="status"></div><div class="inline-error" id="form-error" role="alert"></div>
    <div class="dialog-actions"><button type="button" class="button" data-action="close-dialog">取消</button>
      <button class="button primary" type="submit">保存实绩</button></div></form>`);
  const form=document.querySelector('#receipt-form'), el=id=>form.querySelector('#receipt-'+id);
  const submit=form.querySelector('[type=submit]'), error=form.querySelector('#form-error');
  const tabs=[...form.querySelectorAll('[data-kind]')];
  let kind='receipt', imported=null, reading=0, busy=false, lastRequest='', token='';
  const drafts={};
  const record=(key,m)=>baseline.get(JSON.stringify([key,m]));
  const refill=()=>{
    if(kind!=='receipt')return;
    const current=record(el('product').value,el('month').value);
    el('quantity').value=current?.quantity??'';
    el('source').value=sources.includes(current?.source)?current.source:'SP';
    el('status').value=current?.status||'settled';
    el('batch').value=current?.batch||'';
  };
  const sync=()=>{
    const file=el('file').files.length>0;
    for(const item of form.querySelectorAll('[data-for],[data-manual]')) {
      item.hidden=item.hasAttribute('data-manual') ? file : item.dataset.for!==kind;
      item.querySelector('input,select').disabled=item.hidden;
    }
    tabs.forEach(b=>{b.setAttribute('aria-pressed',String(b.dataset.kind===kind));b.disabled=busy;});
    el('metric').textContent=metrics[kind]+'（辆）';
    el('file').disabled=busy;
    submit.disabled=busy||!canWrite()||(file&&!imported);
    submit.textContent=kind==='receipt'?'保存实绩':'确认补录';
  };
  const clearFile=()=>{
    ++reading;
    el('file').value='';
    imported=null;
    el('count').replaceChildren();
    error.textContent='';
    sync();
  };
  for(const tab of tabs)tab.onclick=()=>{
    if(kind===tab.dataset.kind||busy)return;
    drafts[kind]=[el('product').value,el('month').value,el('quantity').value];
    kind=tab.dataset.kind;
    [el('product').value,el('month').value,el('quantity').value]=drafts[kind]||[initial,month,''];
    clearFile();
  };
  el('day').onchange=()=>{el('period').value=el('day').value.slice(0,7);};
  el('product').onchange=el('month').onchange=refill;
  refill();sync();
  el('template').onclick=async()=>{
    try {await template(kind,models,el('month').value||month);}
    catch(err){error.textContent=err.message;}
  };
  el('file').onchange=async()=>{
    const ticket=++reading, file=el('file').files[0];
    imported=null;error.textContent='';el('count').replaceChildren();sync();
    if(!file)return;
    try {
      const sheets=await readWorkbook(file);
      if(ticket!==reading)return;
      imported=importRows(sheets,models,kind);
      const months=imported.map(r=>r.month).sort();
      el('count').innerHTML=`<div class="entry-file-head"><strong>${metrics[kind]} · ${imported.length} 条</strong>
        <span>${esc(months[0])}${months[0]===months.at(-1)?'':' — '+esc(months.at(-1))}</span>
        <button class="text-button" type="button">移除</button></div>
        <div class="table-scroll"><table class="detail-table"><thead><tr><th>车型</th><th>月份</th><th class="number">数量</th></tr></thead>
        <tbody>${imported.slice(0,50).map(r=>`<tr><td>${esc(labels.get(r.model_key))}</td><td>${esc(r.month)}</td><td class="number">${r.quantity}</td></tr>`).join('')}</tbody></table></div>
        ${imported.length>50?'<small>预览前 50 条</small>':''}`;
    } catch(err){
      if(ticket!==reading)return;
      error.textContent=err.message;
      el('count').innerHTML='<button class="text-button" type="button">移除文件</button>';
    }
    el('count').querySelector('button').onclick=clearFile;
    sync();
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(busy||submit.disabled||!canWrite()||(el('file').files.length&&!imported))return;
    const rows=imported||[{model_key:el('product').value,month:el('month').value,quantity:Number(el('quantity').value)}];
    const body={owner:el('owner').value.trim(),changes:rows};
    if(kind==='receipt'){
      body.scope='model';
      body.changes=rows.map(r=>({...r,revision:record(r.model_key,r.month)?.revision||0,
        source:el('source').value,status:el('status').value,batch:el('batch').value.trim()}));
    }else{
      body.kind=kind;
      if(kind==='sop')Object.assign(body,{business_date:el('date').value,label:el('label').value.trim()});
      else body.committee={level:Number(el('level').value),meeting_date:el('day').value,
        period:el('period').value,meeting_no:Number(el('number').value)};
      const fingerprint=JSON.stringify(body);
      if(lastRequest!==fingerprint){token=requestId();lastRequest=fingerprint;}
      body.request_id=token;
    }
    busy=true;sync();
    try{await save(body);}
    catch(err){error.textContent=err.message;busy=false;sync();}
  };
}
