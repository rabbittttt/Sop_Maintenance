import {readWorkbook} from './reconcile_ingest/index.mjs';

const headers = ['品牌','车型','月份','实际入库量'];
const statuses = {待结算:'pending',已结算:'settled',已更正:'corrected'};
const sources = ['SP','IoC'];
const clean = value => String(value ?? '').trim();

export function importRows(sheets, models) {
  const result = [], seen = new Set();
  for (const sheet of sheets) {
    if (!sheet.rows.length) continue;
    const names = sheet.rows[0].map(clean);
    // Older exported templates use the former label for the same quantity.
    if (!names.includes('实际入库量') && names.includes('实际发货量')) {
      names[names.indexOf('实际发货量')] = '实际入库量';
    }
    if (!headers.every(name => names.includes(name))) throw new Error(`工作表“${sheet.name}”缺少表头：${headers.join('、')}`);
    for (const [i,row] of sheet.rows.slice(1).entries()) {
      const get = name => clean(row[names.indexOf(name)]);
      if (!get('实际入库量')) continue;
      const fail = message => { throw new Error(`${sheet.name} 第 ${i+2} 行：${message}`); };
      const choices = models.filter(p => p.brand===get('品牌') && p.model===get('车型') &&
        (!get('所属汇总代际') || (p.parent_generation || '—')===get('所属汇总代际')));
      if (choices.length!==1) fail('车型年款未找到或不唯一');
      const month = get('月份').replace(/-01$/, '');
      if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) fail('月份需为 YYYY-MM');
      const qty = get('实际入库量');
      if (!/^\d+$/.test(qty) || Number(qty)>1e12) fail('入库量需为非负整数且不超过一万亿');
      const key = JSON.stringify([choices[0].key,month]);
      if (seen.has(key)) fail('车型和月份重复');
      seen.add(key);
      result.push({model_key:choices[0].key, month, quantity:Number(qty)});
    }
  }
  if (!result.length) throw new Error('表格中没有填写入库量');
  return result;
}

export function openReceiptEditor({models,records,initial,month,owner,esc,opt,openDialog,exportCSV,save}) {
  const baseline = new Map(records.map(r=>[JSON.stringify([r.model_key,r.month]),r]));
  const record = (key,m) => baseline.get(JSON.stringify([key,m]));
  openDialog(`<form id="receipt-form"><h2>维护入库实绩</h2><div class="form-grid">
    <label class="field full">车型<select id="receipt-product">${models.map(p=>opt(p.key,[p.brand,p.model,p.parent_generation].filter(Boolean).join(' · '),initial)).join('')}</select></label>
    <label class="field">月份<input id="receipt-month" type="month" value="${esc(month)}" required></label>
    <label class="field">实际入库量（辆）<input id="receipt-quantity" type="number" min="0" max="1000000000000" step="1" required></label>
    <label class="field">来源<select id="receipt-source">${sources.map(s=>opt(s,s,'SP')).join('')}</select></label>
    <label class="field">结算状态<select id="receipt-status">${Object.entries(statuses).map(([label,value])=>opt(value,label,'settled')).join('')}</select></label>
    <label class="field">维护人<input id="receipt-owner" value="${esc(owner)}" required></label>
    <label class="field">实绩批次<input id="receipt-batch" required maxlength="100"></label>
    <label class="field full">批量导入表格<input id="receipt-file" type="file" accept=".xlsx,.xls,.csv"></label>
    </div><p id="receipt-count" role="status"></p><div id="form-error" class="inline-error" role="alert"></div>
    <div class="dialog-actions"><button type="button" class="button secondary" id="receipt-template">下载导入模板</button><button type="button" class="button secondary" data-action="close-dialog">取消</button><button class="button primary" type="submit">保存实绩</button></div></form>`);
  const form=document.querySelector('#receipt-form'), el=id=>form.querySelector('#receipt-'+id);
  const submit=form.querySelector('[type=submit]'), error=form.querySelector('#form-error');
  let imported=null, reading=0;
  const refill=()=>{
    const current=record(el('product').value,el('month').value);
    el('quantity').value=current?.quantity??'';
    el('source').value=sources.includes(current?.source)?current.source:'SP';
    el('status').value=current?.status||'settled';
    el('batch').value=current?.batch||'';
  };
  refill(); el('product').onchange=el('month').onchange=refill;
  el('template').onclick=()=>exportCSV('入库实绩导入模板.csv',[...headers,'所属汇总代际'],
    models.map(p=>[p.brand,p.model,el('month').value,'',p.parent_generation||'—']));
  el('file').onchange=async()=>{
    const ticket=++reading, file=el('file').files[0];
    imported=null;error.textContent='';el('count').textContent='';
    for(const name of ['product','month','quantity']) el(name).disabled=!!file;
    submit.disabled=!!file;
    if(!file)return;
    try {
      const rows=importRows(await readWorkbook(file),models);
      if(ticket!==reading)return;
      imported=rows;el('count').textContent=`待保存 ${rows.length} 条实绩`;submit.disabled=false;
    } catch(err){if(ticket===reading)error.textContent=err.message;}
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(submit.disabled || (el('file').files.length&&!imported))return;
    submit.disabled=true;error.textContent='';
    const rows=imported||[{model_key:el('product').value,month:el('month').value,quantity:Number(el('quantity').value)}];
    try {await save({scope:'model',owner:el('owner').value.trim(),changes:rows.map(r=>({...r,
      revision:record(r.model_key,r.month)?.revision||0,source:el('source').value,status:el('status').value,batch:el('batch').value.trim()}))});}
    catch(err){error.textContent=err.message;submit.disabled=false;}
  };
}
