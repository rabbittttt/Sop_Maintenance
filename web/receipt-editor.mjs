import {checkFileSize,loadWorkbookParser,readWorkbook} from './reconcile_ingest/index.mjs';

const metrics = {committee:'计委决策量',receipt:'实际入库量'};
const statuses = {待结算:'pending',已结算:'settled'};
const clean = value => String(value ?? '').trim();
const cellKey = (key,month) => JSON.stringify([key,month]);

function monthKey(value,period) {
  const text = clean(value);
  // Keep January intact. Excel may also return an explicit first-of-month date.
  const parts = /^(\d{4})[-./年](\d{1,2})(?:月|[-./]01)?$/.exec(text);
  const month = parts?.[2] || (period && /^(\d{1,2})月$/.exec(text)?.[1]);
  if (!month || +month<1 || +month>12) return '';
  const suffix='-'+month.padStart(2,'0');
  if (parts) return parts[1]+suffix;
  if (!Array.isArray(period)) return period+suffix;
  const matches=period.filter(m=>m.endsWith(suffix));
  if (matches.length>1) throw new Error(`${text} 对应多个年份，请使用 YYYY-MM`);
  return matches[0] || '';
}

// A plan starts at M. Levels 1 and 2 also cover the annual horizon in store.horizon.
export function entryMonthCount(start, level) {
  const m=Number(start.slice(5));
  if (level!==1 && level!==2) return 7;
  const annualEnd=m>=9?24:12;
  return Math.max(7,annualEnd-m+1);
}

function quantity(raw) {
  // An integer stored by Excel may be a few floating-point steps off its displayed value.
  if (typeof raw==='number' && raw>=0 &&
      Math.abs(raw-Math.round(raw))<=Math.min(1e-7,Math.abs(raw)*Number.EPSILON*8)) raw=Math.round(raw);
  const text=clean(raw);
  return /^\d+$/.test(text) && Number(text)<=1e12 ? Number(text) : null;
}

export function importRows(sheets,models,kind='receipt',period) {
  if (!Object.hasOwn(metrics,kind)) throw new Error('仅支持补录计委决策量和实际入库量');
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
        const month = monthKey(name,period);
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
      if (!choices.length && kind==='committee') fail('所选决策范围内未找到该车型年款');
      if (choices.length!==1) fail('车型年款未找到或不唯一');
      for (const col of columns) {
        const raw=row[col.index];
        if (!clean(raw)) continue;
        const month=col.month || monthKey(get('月份'),period);
        if (!month) fail('月份需为 YYYY-MM');
        if (Array.isArray(period) && !period.includes(month))
          fail(`${month} 超出补录范围 ${period[0]} 至 ${period.at(-1)}`);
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

async function template(kind,models,months,scope) {
  await loadWorkbookParser();
  const {utils,writeFile}=globalThis.XLSX;
  const book=utils.book_new(), metric=metrics[kind];
  const columns=[
    {name:'品牌',width:12,value:p=>p.brand},
    {name:'车型',width:30,value:p=>p.model}
  ];
  if (kind==='receipt') columns.push({name:'所属汇总代际',width:24,value:p=>p.parent_generation||'—'});
  columns.push({name:'补录类型',width:18,value:()=>metric});
  const sheet=utils.aoa_to_sheet([[...columns.map(c=>c.name),...months],
    ...models.map(p=>columns.map(c=>c.value(p)))]);
  sheet['!cols']=[...columns.map(c=>c.width),...months.map(()=>13)].map(wch=>({wch}));
  utils.book_append_sheet(book,sheet,metric);
  const name=scope?`${scope}_${months[0]}至${months.at(-1)}`:months[0].slice(0,4);
  writeFile(book,`${metric}补录模板_${name}.xlsx`);
}

const meetingKey=(period,level,no,brand='')=>Number(level)===3?[period,3,Number(no),brand||''].join('|'):[period,Number(level),Number(no)].join('|');

function groupMeetings(items) {
  const meetings=new Map();
  for (const item of items) {
    if (item.correction_status==='已作废') continue;
    const key=meetingKey(item.period,item.level,item.meeting_no??1,item.brand||'');
    if (!meetings.has(key)) meetings.set(key,{item,dates:new Set(),owners:new Map()});
    const group=meetings.get(key);
    group.owners.set(item.id,item.owner);
    if (item.meeting_date) group.dates.add(item.meeting_date);
    if (item.start_month && item.start_month<(group.start||item.period)) group.start=item.start_month;
    if (item.end_month && (!group.end || item.end_month>group.end)) group.end=item.end_month;
  }
  return meetings;
}

function meetingCells(rows,owners,canCorrectRecord,aliases={}) {
  const cells=new Map();
  for (const {model_key,month,sop,decision_id} of rows) {
    // SOP confirmations can include blank months. Only an explicit amount, including zero, occupies a cell.
    if (sop==null) continue;
    const key=cellKey(aliases[model_key]||model_key,month);
    if (!cells.has(key)) cells.set(key,{values:new Set(),sources:[],decision_id,previous:sop});
    const cell=cells.get(key);
    cell.values.add(sop);
    cell.sources.push(`#${decision_id} · ${sop}`);
  }
  for (const cell of cells.values()) {
    cell.text=[...cell.values].join(' / ');
    if (cell.sources.length>1) cell.lock='同一车型月份有多条计委记录，请在历史快照中逐条核对。';
    else if (!canCorrectRecord(owners.get(cell.decision_id))) cell.lock='仅原维护人或管理员可以更正这笔记录。';
  }
  return cells;
}

export function openReceiptEditor({host,actions,models,records,initial,month,yearMonths,shift,kind,owner,esc,opt,icon,
    save,cancel,today,requestId,canWrite,canCorrectRecord,identified,api,committeeBatchTitle,committeeBatchKey,committeeLevelLabel,committeeSelectionControls,scopeModels,modelAliases,initialScope}) {
  const year=month.slice(0,4);
  const baseline = new Map(records.map(r=>[cellKey(r.model_key,r.month),r]));
  const receiptModels=models;
  const selection={scope:initialScope,
    brands:initialScope==='brands'?[...new Set(models.map(p=>p.brand))]:[],
    model_keys:initialScope==='models'?models.map(p=>p.key):[]};
  const labels = new Map(scopeModels.map(p=>[p.key,[p.brand,p.model,p.parent_generation].filter(Boolean).join(' · ')]));
  const record = (key,m)=>baseline.get(cellKey(key,m));
  host.innerHTML=`<form id="receipt-form" class="card match-report grid-editing" aria-label="数据补录">
    <div class="panel-head">
      <div class="segmented entry-tabs" role="group" aria-label="补录类型">${Object.entries(metrics).map(([id,title])=>
        `<button type="button" data-kind="${id}">${title}</button>`).join('')}</div>
      <div class="entry-range">
        <label class="field inline-field" data-for="committee">计委级别<select id="receipt-level" required><option value="">选择级别</option>
          ${['一级计委','二级计委','三级计委'].map((l,i)=>opt(String(i+1),l)).join('')}</select></label>
        <label class="field inline-field" data-for="receipt">补录周期<select id="receipt-range">
          <option value="annual">${esc(year)}年全年</option><option value="rolling">M+6</option>
        </select></label>
        <label class="field inline-field"><span id="receipt-start-label">计划起月</span><input id="receipt-start" type="month" min="1900-01" max="2199-06" required></label>
        <label class="field inline-field" data-for="committee">计划止月<input id="receipt-end" type="month" max="2199-12" required></label>
        <button type="button" class="text-button" id="receipt-reset-end" hidden>恢复默认</button>
        <output class="sheet-meta" id="receipt-through" for="receipt-start"></output>
      </div>
      <div class="toolbar">
        <button type="button" class="button small" id="receipt-template">${icon('export')}下载模板</button>
        <button type="button" class="button primary small" id="receipt-import">${icon('import')}批量导入</button>
        <input id="receipt-file" type="file" accept=".xlsx,.xls,.csv" hidden>
      </div>
    </div>
    <div class="entry-fields">
      <label class="field entry-meetings" data-for="committee">计委记录<select id="receipt-meeting"><option value="">正在读取…</option></select></label>
      <label class="field" data-for="committee">实际决议日期<input type="date" id="receipt-day" required max="${esc(today)}"></label>
      <label class="field" data-for="committee">决策期次<input type="month" id="receipt-period" required max="${esc(today.slice(0,7))}"></label>
      <label class="field entry-number" data-for="committee">会议次数<input id="receipt-number" type="number" min="1" step="1" required value="1"></label>
      <label class="field" data-for="committee">决策范围<select id="receipt-scope" required>
        ${[['all','全部'],['brands','按品牌'],['models','按车型']].map(([v,l])=>opt(v,l,selection.scope)).join('')}
      </select></label>
      <label class="field" data-for="receipt">结算状态<select id="receipt-status">${Object.entries(statuses).map(([label,value])=>opt(value,label,'settled')).join('')}</select></label>
      <label class="field" data-for="receipt">实绩批次<input id="receipt-batch" required maxlength="100"></label>
      <label class="field" ${identified?'hidden':''}>维护人<input id="receipt-owner" ${identified?'':'required'} value="${esc(owner)}" maxlength="100"></label>
      <label class="field" hidden>更正原因<input id="receipt-reason" maxlength="500" autocomplete="off" required disabled></label>
      <span class="sheet-meta" id="receipt-count" role="status"></span>
    </div>
    <div id="receipt-selection" hidden></div>
    <div class="inline-error" id="receipt-warning" role="alert" hidden><span></span> <button type="button" class="text-button" id="receipt-retry" hidden>重新读取</button></div>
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
  const range=el('range'), start=el('start'), period=el('period'), level=el('level');
  const end=el('end'), resetEnd=el('reset-end'), through=el('through');
  const meeting=el('meeting'), day=el('day'), number=el('number'), warning=el('warning'), retry=el('retry');
  const scope=el('scope'), choices=el('selection'), reason=el('reason');
  const useStart=()=>kind==='committee' || range.value==='rolling';
  const chosenStarts={};
  let months=[], suggestedPeriod='', customEnd=null;
  let imported=null, reading=false, busy=false, lastRequest='', token='', selectedInput=null;
  const current=initial && record(initial.key,month);
  const edits=new Map();
  let meetings=null, activeMeeting=null, existing=new Map(), visibleCount=0;
  let loading=false, failure='', autoDay='', pending=[], correctionCount=0, readVersion=0;
  const previous=row=>existing.get(cellKey(row.model_key,row.month));
  const existingAmount=row=>{
    const cell=previous(row);
    return cell?esc(cell.text):'<span class="missing">—</span>';
  };
  const same=(cell,qty)=>cell.values.size===1 && cell.values.has(qty);

  // The meeting, not the latest model plan, determines which cells are occupied.
  async function readMeetings() {
    loading=true;
    failure='';
    sync();
    try {
      const {items}=await api('/api/committee-decisions');
      if (!form.isConnected) return;
      meetings=groupMeetings(items);
      meeting.innerHTML=opt('',`新增会议（已有 ${meetings.size} 场）`,'')+
        [...meetings].map(([key,{item,dates}])=>opt(key,
          `${[...dates].join(' / ')||'决议日待补'} · ${committeeBatchTitle(item)}`)).join('');
    } catch(err) {
      failure=`计委记录读取失败，${err.message}`;
      meeting.options[0].textContent='读取失败';
    }
    loading=false;
    matchMeeting();
  }

  const levelLabel=(lvl,brand='')=>committeeLevelLabel?committeeLevelLabel(lvl,brand):((Number(lvl)===3&&brand?brand:'')+(['','一级计委','二级计委','三级计委'][Number(lvl)]||'计委'));
  const selectedBrand=()=>{
    if (selection.scope==='brands') return selection.brands.length===1?selection.brands[0]:'';
    if (selection.scope==='models') {
      const byKey=new Map(scopeModels.map(p=>[p.key,p.brand]));
      const found=new Set(selection.model_keys.map(k=>byKey.get(k)||'').filter(Boolean));
      return found.size===1?[...found][0]:'';
    }
    return '';
  };
  function syncScopeOptions() {
    const isLevel3=Number(level.value)===3;
    const allOption=scope.querySelector('option[value="all"]');
    if (allOption) {
      allOption.hidden=isLevel3;
      allOption.disabled=isLevel3;
    }
  }
  async function matchMeeting() {
    const key=meetingKey(period.value,level.value,number.value,selectedBrand());
    const group=meetings?.get(key)??null;
    meeting.value=group?key:'';
    if (group===activeMeeting) {sync();return;}
    activeMeeting=group;
    const version=++readVersion;
    if (autoDay && day.value===autoDay) day.value='';
    autoDay='';
    if (!day.value && group?.dates.size===1) day.value=autoDay=[...group.dates][0];
    existing=new Map();
    failure='';
    loading=!!group;
    showExisting();
    if (!group) return;
    try {
      // A single detail response includes every valid submission for the same meeting.
      const detail=await api('/api/committee-decisions/'+encodeURIComponent(group.item.id));
      if (!form.isConnected || version!==readVersion) return;
      existing=meetingCells(detail.batch_amounts,group.owners,canCorrectRecord,modelAliases?.[key]);
    } catch(err) {
      if (version!==readVersion) return;
      failure=`计委决策量读取失败，${err.message}`;
    }
    loading=false;
    showExisting();
  }

  function showExisting() {
    if (kind==='committee') {
      visibleCount=0;
      for (const input of grid.querySelectorAll('.entry-qty')) {
        const cell=existing.get(cellKey(models[input.dataset.row].key,months[input.dataset.col]));
        if (cell) visibleCount++;
        const draft=edits.has(input);
        input.readOnly=!!cell?.lock && !draft;
        input.tabIndex=input.readOnly?-1:0;
        input.title=cell?[cell.sources.join('，'),cell.lock].filter(Boolean).join(' · '):'';
        input.defaultValue=cell?.text??'';
        if (draft) update(input);
        else input.value=input.defaultValue;
      }
      for (const td of preview.querySelectorAll('[data-existing]')) {
        td.innerHTML=existingAmount(imported[td.dataset.existing]);
      }
    }
    sync();
  }

  // A status correction can keep the original quantity. Only the explicitly
  // selected cell may be submitted without a quantity edit.
  function metadataChange() {
    return kind==='receipt' && selectedInput!=null && !file.files.length && !edits.size && current?.quantity!=null &&
      (el('status').value!==statusBefore || el('batch').value.trim()!==batchBefore);
  }
  function sync() {
    const metadataOnly=metadataChange();
    const committee=kind==='committee';
    let message=committee?failure:'';
    if (committee && Number(level.value)===3 && !selectedBrand() && (selection.scope==='all' || edits.size || file.files.length)) {
      message='三级计委只能选择单个品牌或同一品牌下的车型。';
    }
    if (committee && activeMeeting?.dates.size && (activeMeeting.dates.size>1 ||
        (day.value && !activeMeeting.dates.has(day.value)))) {
      message=`同次计委的实际决议日期为 ${[...activeMeeting.dates].join('、')}，请核对。`;
    }
    const rows=imported || [...edits.values()];
    pending=[];
    correctionCount=0;
    for (const row of rows) {
      const cell=committee && previous(row);
      if (!cell) pending.push(row);
      else if (!same(cell,row.quantity)) {
        if (cell.lock) {
          message||=`${labels.get(row.model_key)} ${row.month} · ${cell.lock}`;
          continue;
        }
        pending.push({...row,decision_id:cell.decision_id,previous:cell.previous});
        correctionCount++;
      }
    }
    reason.closest('label').hidden=reason.disabled=!correctionCount;
    if (!correctionCount) reason.value='';
    const count=metadataOnly?1:pending.length;
    warning.hidden=!message;
    warning.querySelector('span').textContent=message;
    retry.hidden=!committee || !failure;
    selectedInput?.classList.toggle('changed',metadataOnly || edits.has(selectedInput));
    const locked=busy || reading;
    const keepRange=locked || metadataOnly || !!edits.size || !!file.files.length;
    const keepMeeting=committee && !!activeMeeting && keepRange;
    period.disabled=number.disabled=!committee || keepMeeting;
    const undatedEdit=correctionCount && correctionCount===pending.length && !activeMeeting?.dates.size;
    day.disabled=!committee || undatedEdit || (keepMeeting && activeMeeting.dates.has(day.value));
    meeting.disabled=!committee || !meetings || keepRange;
    scope.disabled=!committee || keepRange;
    const options=choices.querySelector('fieldset');
    if (options) options.disabled=keepRange;
    const noScope=committee && (!models.length || (Number(level.value)===3 && !selectedBrand()));
    range.disabled=keepRange || kind!=='receipt';
    level.disabled=kind!=='committee' || (keepRange && !!level.value);
    start.disabled=keepRange || !useStart();
    end.disabled=resetEnd.disabled=kind!=='committee' || locked || !!file.files.length;
    const invalid=grid.querySelector('[aria-invalid="true"]');
    const saved=committee && activeMeeting?`已有 ${visibleCount} 条 · `:'';
    const summary=correctionCount?`更正 ${correctionCount} 条 · 补录 ${count-correctionCount} 条`:`${saved}待保存 ${count} 条`;
    el('count').textContent=reading?'正在读取文件…':committee && loading?'正在读取计委记录…':summary;
    tabs.forEach(b=>{
      b.setAttribute('aria-pressed',b.dataset.kind===kind);
      b.disabled=keepRange;
    });
    el('template').disabled=locked || !months.length || noScope;
    el('import').disabled=locked || !!edits.size || !months.length || noScope;
    submit.disabled=locked || noScope || (committee && loading) || !!message || !canWrite() || !count || !!invalid;
    submit.textContent=imported?'确认导入':'保存修改';
    back.disabled=busy;
    form.inert=busy;
  }

  function defaultEnd() {
    return start.value && start.validity.valid ? shift(start.value,entryMonthCount(start.value,Number(level.value))-1) : '';
  }

  function renderGrid() {
    choices.hidden=kind!=='committee' || !['brands','models'].includes(selection.scope);
    models=kind==='receipt'?receiptModels:scopeModels.filter(p=>
      selection.scope==='brands'?selection.brands.includes(p.brand):
      selection.scope==='models'?selection.model_keys.includes(p.key):true);
    for(const field of form.querySelectorAll('[data-for]')) {
      field.hidden=field.dataset.for!==kind;
      field.querySelector('input,select').disabled=field.hidden;
    }
    start.closest('label').hidden=!useStart();
    el('start-label').textContent=kind==='committee'?'计划起月':'入库起月';
    start.value=chosenStarts[kind] ?? ((kind==='committee' && period.value) || month);
    through.hidden=kind!=='receipt' || !useStart();
    resetEnd.hidden=kind!=='committee' || customEnd==null;
    end.min=start.value;
    end.value=customEnd ?? defaultEnd();
    grid.scrollLeft=0;
    const invalidStart=useStart() && (!start.value || !start.validity.valid);
    if (invalidStart || (kind==='committee' && (!end.value || !end.validity.valid))) {
      months=[];
      grid.replaceChildren();
      through.textContent='';
      selectedInput=null;
      visibleCount=0;
      error.textContent=invalidStart?'请选择有效的补录起月':
        end.validity.rangeUnderflow?'计划止月不能早于计划起月':'请选择有效的计划止月';
      sync();
      return;
    }
    const count=kind==='committee'?end.valueAsNumber-start.valueAsNumber+1:7;
    months=useStart()?Array.from({length:count},(_,i)=>shift(start.value,i)):yearMonths(year);
    through.textContent=through.hidden?'':`至 ${months.at(-1).replace('-','.')}`;
    grid.innerHTML=`<table class="match-table entry-table" style="--entry-months:${months.length}" aria-label="${metrics[kind]}补录">
      <thead><tr><th scope="col" class="match-first">品牌 / 车型</th>
      ${months.map(m=>`<th scope="col"${useStart() && m===start.value?' class="is-current"':''}>${m.replace('-','.')}</th>`).join('')}</tr></thead>
      <tbody>${models.map((p,i)=>`<tr><th class="match-first" scope="row">${esc(p.brand)} · ${esc(p.model)}
        ${p.parent_generation?`<small>${esc(p.parent_generation)}</small>`:''}</th>
        ${months.map((m,j)=>{
          const value=kind==='receipt'?record(p.key,m)?.quantity:null;
          return `<td><input class="grid-quantity entry-qty" inputmode="numeric" autocomplete="off" data-row="${i}" data-col="${j}"
            aria-label="${esc(labels.get(p.key))} ${m} ${metrics[kind]}" value="${esc(value)}" placeholder="—"></td>`;
        }).join('')}</tr>`).join('')}</tbody></table>`;
    selectedInput=initial && grid.querySelector(`[data-row="${models.indexOf(initial)}"][data-col="${months.indexOf(month)}"]`);
    error.textContent='';
    showExisting();
  }

  function update(input) {
    const value=clean(input.value), qty=quantity(value);
    const changed=!!value && value!==input.defaultValue && (qty==null || qty!==quantity(input.defaultValue));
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
  grid.oninput=e=>{
    update(e.target);
    checkEdits();
  };
  grid.addEventListener('focusin',e=>{if (e.target.matches('.entry-qty')) e.target.select();});
  grid.addEventListener('focusout',e=>{
    const input=e.target;
    if (input.matches('.entry-qty') && !edits.has(input)) input.value=input.defaultValue;
  });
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
        if (input.readOnly) {
          if (quantity(input.value)===quantity(raw)) continue;
          error.textContent=`粘贴第 ${i+1} 行第 ${j+1} 列 · ${input.title}`;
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
    if (kind==='committee' && !meetings && !loading) readMeetings();
  };
  function renderChoices() {
    choices.innerHTML=committeeSelectionControls({...selection,level:Number(level.value)},scopeModels);
  }
  scope.onchange=()=>{
    selection.scope=scope.value;
    if (Number(level.value)===3 && selection.scope==='models') {
      const byKey=new Map(scopeModels.map(p=>[p.key,p.brand]));
      const found=new Set(selection.model_keys.map(k=>byKey.get(k)||'').filter(Boolean));
      if (found.size>1) selection.model_keys=[];
    }
    renderChoices();
    renderGrid();
    matchMeeting();
  };
  choices.onchange=()=>{
    const field=selection.scope==='brands'?'brands':'model_keys';
    selection[field]=[...choices.querySelectorAll('[data-committee-selection]:checked')].map(input=>input.value);
    if (Number(level.value)===3 && selection.scope==='models') {
      const inputs=[...choices.querySelectorAll('[data-committee-selection][data-committee-brand]')];
      const lockedBrand=inputs.find(input=>input.checked)?.dataset.committeeBrand||'';
      for (const input of inputs) input.disabled=!!lockedBrand && input.dataset.committeeBrand!==lockedBrand;
    }
    choices.querySelector('#grid-committee-count').textContent=selection[field].length;
    renderGrid();
    matchMeeting();
  };
  range.onchange=renderGrid;
  start.oninput=()=>{chosenStarts[kind]=start.value;renderGrid();};
  function changeRange(nextEnd) {
    // The start is fixed while editing. Never drop a filled month, including an explicit zero.
    const last=nextEnd ?? defaultEnd();
    if (edits.size && (!last || last>end.max || [...edits.values()].some(row=>row.month>last))) {
      end.value=months.at(-1);
      error.textContent='计划止月超出有效范围或会移除已填数量，请核对后再调整';
      return;
    }
    customEnd=nextEnd;
    const draft=[...edits.keys()], draftReason=reason.value;
    if (draft.length) chosenStarts.committee=start.value;
    edits.clear();
    renderGrid();
    for (const old of draft) {
      const input=grid.querySelector(`[data-row="${old.dataset.row}"][data-col="${old.dataset.col}"]`);
      input.value=old.value;
      update(input);
    }
    if (draft.length) {showExisting();checkEdits();reason.value=draftReason;}
  }
  level.onchange=()=>{
    const keep=busy || reading || !!edits.size || !!file.files.length;
    if (Number(level.value)===3 && !keep) {
      if (selection.scope==='all') {
        selection.scope='brands';
        scope.value='brands';
      }
      if (selection.brands.length>1) selection.brands=[];
      if (selection.model_keys.length>1) {
        const byKey=new Map(scopeModels.map(p=>[p.key,p.brand]));
        const found=new Set(selection.model_keys.map(k=>byKey.get(k)||'').filter(Boolean));
        if (found.size>1) selection.model_keys=[];
      }
    }
    syncScopeOptions();
    renderChoices();
    changeRange(customEnd);
    matchMeeting();
  };
  end.oninput=()=>changeRange(end.value);
  resetEnd.onclick=()=>changeRange(null);
  function followPeriod() {
    if (chosenStarts.committee==null && !start.disabled) renderGrid();
    matchMeeting();
  }
  period.oninput=()=>{suggestedPeriod='';followPeriod();};
  number.oninput=matchMeeting;
  day.onchange=()=>{
    autoDay='';
    if (!period.value || period.value===suggestedPeriod) {
      suggestedPeriod=day.value.slice(0,7);
      period.value=suggestedPeriod;
      followPeriod();
    } else sync();
  };
  meeting.onchange=()=>{
    const group=meetings.get(meeting.value);
    level.value=group?.item.level??'';
    period.value=group?.item.period??'';
    number.value=group?.item.meeting_no??1;
    suggestedPeriod=autoDay=day.value='';
    // Opening a meeting includes earlier and extended plan months as well as the default horizon.
    if (group?.item.level===3 && group.item.brand) {
      selection.scope='brands';
      selection.brands=[group.item.brand];
      scope.value='brands';
    }
    syncScopeOptions();
    renderChoices();
    chosenStarts.committee=group?.start;
    const first=group?.start||period.value;
    const last=first && shift(first,entryMonthCount(first,Number(level.value))-1);
    customEnd=group?.end>last?group.end:null;
    renderGrid();
    matchMeeting();
  };
  retry.onclick=()=>{
    if (!meetings) readMeetings();
    else {activeMeeting=null;matchMeeting();}
  };
  back.onclick=()=>{if(!busy)cancel();};
  el('template').onclick=async()=>{
    if (kind==='committee' && !level.reportValidity())return;
    const scope=kind==='committee'?levelLabel(Number(level.value),selectedBrand()):useStart()?'M+6':'';
    try {await template(kind,models,months,scope);}
    catch(err){error.textContent=err.message;}
  };
  el('import').onclick=()=>{if(kind!=='committee'||level.reportValidity())file.click();};
  file.onchange=async()=>{
    const source=file.files[0];
    if(!source || busy || reading || edits.size || el('import').disabled)return;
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
      const rows=importRows(await readEntryFile(source),models,kind,useStart()?months:year);
      const periods=rows.map(r=>r.month).sort();
      preview.querySelector('strong').textContent+=` · ${new Set(rows.map(r=>r.model_key)).size} 款 · ${periods[0]}${periods[0]===periods.at(-1)?'':' — '+periods.at(-1)}`;
      const pageSize=50;
      preview.insertAdjacentHTML('beforeend',`<div class="table-scroll"><table class="detail-table"><thead><tr>
        <th>品牌 / 车型</th><th>月份</th><th class="number">${kind==='receipt'?'原入库量':'已有决策量'}</th><th class="number">${metrics[kind]}</th></tr></thead>
        <tbody></tbody></table></div>
        <div class="table-footer" ${rows.length<=pageSize?'hidden':''}>
          <button type="button" class="text-button">上一页</button><span></span>
          <button type="button" class="text-button">下一页</button></div>`);
      const pager=preview.querySelector('.table-footer'), [prev,next]=pager.querySelectorAll('button');
      function showPage(start) {
        const end=Math.min(start+pageSize,rows.length);
        preview.querySelector('tbody').innerHTML=rows.slice(start,end).map((r,i)=>`<tr><td>${esc(labels.get(r.model_key))}</td><td>${r.month}</td>
          ${kind==='receipt'?`<td class="number">${record(r.model_key,r.month)?.quantity??'—'}</td>`:
            `<td class="number" data-existing="${start+i}">${existingAmount(r)}</td>`}<td class="number">${r.quantity}</td></tr>`).join('');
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
    const rows=metadataChange()?[{model_key:initial.key,month,quantity:current.quantity}]:pending;
    const body={owner:el('owner').value.trim(),changes:rows};
    if(kind==='receipt'){
      body.scope='model';
      body.changes=rows.map(r=>({...r,revision:record(r.model_key,r.month)?.revision||0,
        status:el('status').value,batch:el('batch').value.trim()}));
    }else{
      body.kind='committee';
      if (correctionCount) {
        body.reason=reason.value.trim();
        if (!body.reason) {error.textContent='请填写更正原因';reason.focus();return;}
        if (!window.confirm(`确认更正 ${correctionCount} 条计委决策量${rows.length>correctionCount?'，并补录 '+(rows.length-correctionCount)+' 条':''}？更正将按原决议日期同步适用的 SOP 计划和关联记录。`)) return;
      }
      body.plan_start=months[0];
      body.plan_end=months.at(-1);
      body.committee={level:Number(level.value),meeting_date:day.value,period:period.value,
        meeting_no:Number(number.value),scope:selection.scope};
      if (selection.scope==='brands') body.committee.brands=selection.brands;
      if (selection.scope==='models') body.committee.model_keys=selection.model_keys;
      const fingerprint=JSON.stringify(body);
      if(lastRequest!==fingerprint){token=requestId();lastRequest=fingerprint;}
      body.request_id=token;
    }
    busy=true;sync();
    try{await save(body);}
    catch(err){error.textContent=err.message;busy=false;sync();}
  };
  const statusBefore=current?.status==='pending'?'pending':'settled', batchBefore=current?.batch||'';
  el('status').value=statusBefore;
  el('batch').value=batchBefore;
  for (const field of ['status','batch']) el(field).oninput=sync;
  syncScopeOptions();
  renderChoices();
  renderGrid();
  if (kind==='committee') readMeetings();
  if (selectedInput) {
    selectedInput.focus({preventScroll:true});
    selectedInput.scrollIntoView({block:'nearest',inline:'nearest'});
  }
}
