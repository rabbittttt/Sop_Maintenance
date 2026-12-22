import {checkFileSize,loadWorkbookParser,readWorkbook} from './reconcile_ingest/index.mjs?v=history-entry-1';

const metrics = {sop:'SOP计划量',committee:'计委决策量',receipt:'实际入库量'};
const statuses = {待结算:'pending',已结算:'settled',已更正:'corrected'};
const sources = ['SP','IoC'];
const clean = value => String(value ?? '').trim();
const cellKey = (key,month) => JSON.stringify([key,month]);

function monthKey(value,year) {
  const text = clean(value);
  // Keep January intact. Excel may also return an explicit first-of-month date.
  const parts = /^(\d{4})[-./年](\d{1,2})(?:月|[-./]01)?$/.exec(text);
  const month = parts?.[2] || (year && /^(\d{1,2})月$/.exec(text)?.[1]);
  if (!month || +month<1 || +month>12) return '';
  return (parts?.[1] || year)+'-'+month.padStart(2,'0');
}

function quantity(raw) {
  // An integer stored by Excel may be a few floating-point steps off its displayed value.
  if (typeof raw==='number' && raw>=0 &&
      Math.abs(raw-Math.round(raw))<=Math.min(1e-7,Math.abs(raw)*Number.EPSILON*8)) raw=Math.round(raw);
  const text=clean(raw);
  return /^\d+$/.test(text) && Number(text)<=1e12 ? Number(text) : null;
}

export function importRows(sheets,models,kind='receipt',year) {
  const result = [], seen = new Set(), metric = metrics[kind];
  for (const sheet of sheets) {
    if (!sheet.rows.length || sheet.rows.every(row=>row.every(v=>!clean(v)))) continue;
    if (sheet.formulaCells?.length) throw new Error(`${sheet.name}!${sheet.formulaCells[0]} 含公式，请粘贴为数值`);
    const names = sheet.rows[0].map(clean);
    if (kind==='receipt' && !names.includes(metric) && names.includes('实际发货量')) {
      names[names.indexOf('实际发货量')] = metric;
    }
    const long = names.includes('月份');
    const required = long ? ['品牌','车型','月份',metric] : ['品牌','车型'];
    if (!required.every(name=>names.filter(n=>n===name).length===1) ||
        ['所属汇总代际','补录类型'].some(name=>names.filter(n=>n===name).length>1)) {
      throw new Error(`工作表“${sheet.name}”的表头缺失或重复，需包含${required.join('、')}`);
    }
    const columns = [];
    if (long) columns.push({index:names.indexOf(metric)});
    else {
      for (const [index,name] of names.entries()) {
        if (['品牌','车型','所属汇总代际','补录类型'].includes(name)) continue;
        if (!name && sheet.rows.every(row=>!clean(row[index]))) continue;
        const month = monthKey(name,year);
        if (!month || columns.some(col=>col.month===month))
          throw new Error(`工作表“${sheet.name}”第 ${index+1} 列月份表头无效或重复`);
        columns.push({index,month});
      }
      if (!columns.length) throw new Error(`工作表“${sheet.name}”缺少月份表头`);
    }
    for (const [i,row] of sheet.rows.slice(1).entries()) {
      const get = name => clean(row[names.indexOf(name)]);
      const fail = message => { throw new Error(`${sheet.name} 第 ${i+2} 行：${message}`); };
      if (!columns.some(col=>clean(row[col.index]))) continue;
      if (get('补录类型') && get('补录类型')!==metric) fail(`补录类型与${metric}不符`);
      const choices = models.filter(p=>p.brand===get('品牌') && p.model===get('车型') &&
        (!get('所属汇总代际') || (p.parent_generation || '—')===get('所属汇总代际')));
      if (choices.length!==1) fail('车型年款未找到或不唯一');
      for (const col of columns) {
        const raw=row[col.index];
        if (!clean(raw)) continue;
        const month=col.month || monthKey(get('月份'),year);
        if (!month) fail('月份需为 YYYY-MM');
        const qty=quantity(raw);
        if (qty==null) fail(`${month} ${metric}需为非负整数且不超过一万亿`);
        const key=cellKey(choices[0].key,month);
        if (seen.has(key)) fail(`${month} 车型和月份重复`);
        seen.add(key);
        result.push({model_key:choices[0].key,month,quantity:qty});
      }
    }
  }
  if (!result.length) throw new Error(`表格中没有填写${metric}`);
  if (result.length>20000) throw new Error('每次最多导入 20000 条数据');
  return result;
}

async function readEntryFile(file) {
  if (!/\.csv$/i.test(file.name)) return readWorkbook(file);
  checkFileSize(file);
  // The workbook parser expects a BOM for Chinese CSV headers.
  const bytes=new Uint8Array(await file.arrayBuffer());
  if ((bytes[0]===0xff && bytes[1]===0xfe) || (bytes[0]===0xfe && bytes[1]===0xff) ||
      (bytes[0]===0xef && bytes[1]===0xbb && bytes[2]===0xbf)) return readWorkbook(file);
  let text;
  try {text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}
  catch {text=new TextDecoder('gb18030').decode(bytes);}
  return readWorkbook(new File(['\ufeff',text],file.name));
}

async function template(kind,models,months) {
  await loadWorkbookParser();
  const {utils,writeFile}=globalThis.XLSX;
  const book=utils.book_new(), metric=metrics[kind];
  const sheet=utils.aoa_to_sheet([['品牌','车型','所属汇总代际','补录类型',...months],
    ...models.map(p=>[p.brand,p.model,p.parent_generation||'—',metric])]);
  sheet['!cols']=[12,30,24,18,...months.map(()=>13)].map(wch=>({wch}));
  utils.book_append_sheet(book,sheet,metric);
  writeFile(book,`${metric}补录模板_${months[0].slice(0,4)}.xlsx`);
}

export function openReceiptEditor({host,actions,models,records,initial,month,months,kind,owner,esc,opt,icon,save,cancel,today,requestId,canWrite,identified}) {
  const baseline = new Map(records.map(r=>[cellKey(r.model_key,r.month),r]));
  const labels = new Map(models.map(p=>[p.key,[p.brand,p.model,p.parent_generation].filter(Boolean).join(' · ')]));
  const record = (key,m)=>baseline.get(cellKey(key,m));
  host.innerHTML=`<form id="receipt-form" class="card match-report grid-editing" aria-label="数据补录">
    <div class="panel-head">
      <div class="segmented entry-tabs" role="group" aria-label="补录类型">${Object.entries(metrics).map(([id,title])=>
        `<button type="button" data-kind="${id}">${title}</button>`).join('')}</div>
      <div class="toolbar">
        <button type="button" class="button small" id="receipt-template">${icon('export')}下载模板</button>
        <button type="button" class="button primary small" id="receipt-import">${icon('import')}批量导入</button>
        <input id="receipt-file" type="file" accept=".xlsx,.xls,.csv" hidden>
      </div>
    </div>
    <div class="entry-fields">
      <label class="field" data-for="sop">版本日期<input id="receipt-date" type="date" required max="${esc(today)}"></label>
      <label class="field" data-for="sop">版本名称<input id="receipt-label" maxlength="100"></label>
      <label class="field" data-for="committee">计委级别<select id="receipt-level" required><option value="">选择级别</option>
        ${['一级计委','二级计委','三级计委'].map((l,i)=>opt(String(i+1),l)).join('')}</select></label>
      <label class="field" data-for="committee">实际决议日期<input type="date" id="receipt-day" required max="${esc(today)}"></label>
      <label class="field" data-for="committee">决策期次<input type="month" id="receipt-period" required max="${esc(today.slice(0,7))}"></label>
      <label class="field" data-for="committee">会议次数<input id="receipt-number" type="number" min="1" step="1" required value="1"></label>
      <label class="field" data-for="receipt">来源<select id="receipt-source">${sources.map(s=>opt(s,s,'SP')).join('')}</select></label>
      <label class="field" data-for="receipt">结算状态<select id="receipt-status">${Object.entries(statuses).map(([label,value])=>opt(value,label,'settled')).join('')}</select></label>
      <label class="field" data-for="receipt">实绩批次<input id="receipt-batch" required maxlength="100"></label>
      <label class="field" ${identified?'hidden':''}>维护人<input id="receipt-owner" ${identified?'':'required'} value="${esc(owner)}" maxlength="100"></label>
      <span class="sheet-meta" id="receipt-count" role="status"></span>
    </div>
    <div class="inline-error" id="form-error" role="alert"></div>
    <div id="receipt-preview" hidden></div>
    <div class="annual-sheet"><div class="table-scroll match-scroll" id="receipt-grid" tabindex="0"></div></div>
  </form>`;
  actions.innerHTML=`<button class="button small" type="button" id="receipt-cancel">取消</button>
    <button class="button primary small" type="submit" form="receipt-form" id="receipt-save">保存修改</button>`;
  const form=host.querySelector('#receipt-form'), el=id=>form.querySelector('#receipt-'+id);
  const submit=actions.querySelector('#receipt-save'), back=actions.querySelector('#receipt-cancel');
  const error=form.querySelector('#form-error'), grid=el('grid'), preview=el('preview'), file=el('file');
  const tabs=[...form.querySelectorAll('[data-kind]')];
  let imported=null, reading=false, busy=false, lastRequest='', token='', selectedInput=null;
  const current=initial && record(initial.key,month);
  const edits=new Map();

  // A status correction can keep the original quantity. Only the explicitly
  // selected cell may be submitted without a quantity edit.
  function metadataChange() {
    return kind==='receipt' && !file.files.length && !edits.size && current?.quantity!=null &&
      (el('source').value!==sourceBefore || el('status').value!==statusBefore || el('batch').value.trim()!==batchBefore);
  }
  function sync() {
    const metadataOnly=metadataChange();
    const count=imported?.length ?? (metadataOnly?1:edits.size);
    selectedInput?.classList.toggle('changed',metadataOnly || edits.has(selectedInput));
    const locked=busy || reading;
    const invalid=grid.querySelector('[aria-invalid="true"]');
    el('count').textContent=reading?'正在读取文件…':`待保存 ${count} 条`;
    tabs.forEach(b=>{
      b.setAttribute('aria-pressed',b.dataset.kind===kind);
      b.disabled=locked || !!count || !!file.files.length;
    });
    el('import').disabled=locked || !!edits.size;
    submit.disabled=locked || !canWrite() || !count || !!invalid;
    submit.textContent=imported?'确认导入':'保存修改';
    back.disabled=busy;
    form.inert=busy;
  }

  function renderGrid() {
    for(const field of form.querySelectorAll('[data-for]')) {
      field.hidden=field.dataset.for!==kind;
      field.querySelector('input,select').disabled=field.hidden;
    }
    grid.innerHTML=`<table class="match-table entry-table" aria-label="${metrics[kind]}补录">
      <thead><tr><th scope="col" class="match-first">品牌 / 车型</th>
      ${months.map(m=>`<th scope="col">${m.replace('-','.')}</th>`).join('')}</tr></thead>
      <tbody>${models.map((p,i)=>`<tr><th class="match-first" scope="row">${esc(p.brand)} · ${esc(p.model)}
        ${p.parent_generation?`<small>${esc(p.parent_generation)}</small>`:''}</th>
        ${months.map((m,j)=>{
          const value=kind==='receipt'?record(p.key,m)?.quantity:null;
          return `<td><input class="grid-quantity entry-qty" inputmode="numeric" autocomplete="off" data-row="${i}" data-col="${j}"
            aria-label="${esc(labels.get(p.key))} ${m} ${metrics[kind]}" value="${esc(value)}" placeholder="—"></td>`;
        }).join('')}</tr>`).join('')}</tbody></table>`;
    selectedInput=initial && grid.querySelector(`[data-row="${models.indexOf(initial)}"][data-col="${months.indexOf(month)}"]`);
    error.textContent='';
    sync();
  }

  function update(input) {
    const value=clean(input.value), qty=quantity(value);
    const changed=!!value && value!==input.defaultValue;
    input.classList.toggle('changed',changed);
    if (changed && qty==null) input.setAttribute('aria-invalid','true');
    else input.removeAttribute('aria-invalid');
    if (changed) edits.set(input,{model_key:models[input.dataset.row].key,month:months[input.dataset.col],quantity:qty});
    else edits.delete(input);
  }
  function checkEdits() {
    error.textContent=grid.querySelector('[aria-invalid="true"]')?'数量需为非负整数且不超过一万亿':'';
    sync();
  }
  grid.oninput=e=>{update(e.target);checkEdits();};
  grid.onfocusin=e=>{if (e.target.matches('.entry-qty')) e.target.select();};
  grid.onfocusout=e=>{
    if(e.target.matches('.entry-qty') && !clean(e.target.value)) e.target.value=e.target.defaultValue;
  };
  grid.onkeydown=e=>{
    if(e.key!=='Enter'||!e.target.matches('.entry-qty'))return;
    e.preventDefault();
    grid.querySelector(`[data-row="${Number(e.target.dataset.row)+1}"][data-col="${e.target.dataset.col}"]`)?.focus();
  };
  grid.onpaste=e=>{
    if(!e.target.matches('.entry-qty'))return;
    const text=e.clipboardData.getData('text/plain').replace(/\r\n?/g,'\n').replace(/\n$/,'');
    if(!/[\t\n]/.test(text))return;
    e.preventDefault();
    const startRow=Number(e.target.dataset.row), startCol=Number(e.target.dataset.col), cells=[];
    for (const [i,line] of text.split('\n').entries()) {
      for (const [j,raw] of line.split('\t').entries()) {
        if (!clean(raw))continue;
        const input=grid.querySelector(`[data-row="${startRow+i}"][data-col="${startCol+j}"]`);
        if (!input || quantity(raw)==null) {
          error.textContent=`粘贴第 ${i+1} 行第 ${j+1} 列${input?'数量无效':'超出表格范围'}`;
          return;
        }
        cells.push([input,clean(raw)]);
      }
    }
    for (const [input,value] of cells) {input.value=value;update(input);}
    checkEdits();
  };
  for(const tab of tabs)tab.onclick=()=>{
    if(kind===tab.dataset.kind||tab.disabled)return;
    kind=tab.dataset.kind;
    renderGrid();
  };
  el('day').onchange=()=>{el('period').value=el('day').value.slice(0,7);};
  back.onclick=()=>{if(!busy)cancel();};
  el('template').onclick=async()=>{
    try {await template(kind,models,months);}
    catch(err){error.textContent=err.message;}
  };
  el('import').onclick=()=>file.click();
  file.onchange=async()=>{
    const source=file.files[0];
    if(!source || busy || reading || edits.size)return;
    reading=true;
    imported=null;
    error.textContent='';
    grid.hidden=true;
    preview.hidden=false;
    preview.innerHTML=`<div class="panel-head"><strong>${esc(source.name)}</strong>
      <button class="text-button" type="button" disabled>移除文件</button></div>`;
    const remove=preview.querySelector('button');
    remove.onclick=()=>{
      file.value='';imported=null;preview.hidden=true;preview.replaceChildren();
      grid.hidden=false;error.textContent='';sync();
    };
    sync();
    try {
      const rows=importRows(await readEntryFile(source),models,kind,month.slice(0,4));
      const periods=rows.map(r=>r.month).sort();
      preview.querySelector('strong').textContent+=` · ${new Set(rows.map(r=>r.model_key)).size} 款 · ${periods[0]}${periods[0]===periods.at(-1)?'':' — '+periods.at(-1)}`;
      const pageSize=50;
      preview.insertAdjacentHTML('beforeend',`<div class="table-scroll"><table class="detail-table"><thead><tr>
        <th>品牌 / 车型</th><th>月份</th>${kind==='receipt'?'<th class="number">原入库量</th>':''}<th class="number">${metrics[kind]}</th></tr></thead>
        <tbody></tbody></table></div>
        <div class="table-footer" ${rows.length<=pageSize?'hidden':''}>
          <button type="button" class="text-button">上一页</button><span></span>
          <button type="button" class="text-button">下一页</button></div>`);
      const pager=preview.querySelector('.table-footer'), [prev,next]=pager.querySelectorAll('button');
      function showPage(start) {
        const end=Math.min(start+pageSize,rows.length);
        preview.querySelector('tbody').innerHTML=rows.slice(start,end).map(r=>`<tr><td>${esc(labels.get(r.model_key))}</td><td>${r.month}</td>
          ${kind==='receipt'?`<td class="number">${record(r.model_key,r.month)?.quantity??'—'}</td>`:''}
          <td class="number">${r.quantity}</td></tr>`).join('');
        preview.querySelector('.table-scroll').scrollTop=0;
        pager.querySelector('span').textContent=`${start+1}–${end} / ${rows.length}`;
        prev.disabled=start===0;next.disabled=end===rows.length;
        prev.onclick=()=>showPage(start-pageSize);
        next.onclick=()=>showPage(end);
      }
      showPage(0);
      imported=rows;
    } catch(err){error.textContent=err.message;}
    finally{reading=false;remove.disabled=false;sync();}
  };

  form.onsubmit=async event=>{
    event.preventDefault();
    if(busy||submit.disabled||!canWrite())return;
    const rows=imported || (metadataChange()?[{model_key:initial.key,month,quantity:current.quantity}]:[...edits.values()]);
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
  const sourceBefore=sources.includes(current?.source)?current.source:'SP';
  const statusBefore=current?.status||'settled', batchBefore=current?.batch||'';
  el('source').value=sourceBefore;
  el('status').value=statusBefore;
  el('batch').value=batchBefore;
  for (const field of ['source','status','batch']) el(field).oninput=sync;
  renderGrid();
  if (selectedInput) {
    selectedInput.focus({preventScroll:true});
    selectedInput.scrollIntoView({block:'nearest',inline:'nearest'});
  }
}
