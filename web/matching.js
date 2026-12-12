/* Annual matching uses the same model scopes and Sunday cutoffs as the monthly detail. */
let matchYear = '';

function defaultReceiptMonth() {
  const last = shift(state.current_month,-1);
  if (last.slice(0,4) === matchYear) return last;
  return matchYear + (matchYear < last.slice(0,4) ? '-12' : '-01');
}

function matchAverage(scores) {
  const official = scores.filter(value => value != null);
  return official.length ? official.reduce((sum,value) => sum + value,0) / official.length : null;
}

function matchPlanTotal(plans) {
  const known = plans.filter(value => value != null);
  return known.length ? known.reduce((sum,value) => sum + value,0) : null;
}

// WEEK is the Monday of the business week. Its Sunday remains the source cutoff.
function matchMonday(sunday) {
  const day = new Date(sunday + 'T00:00:00Z');
  day.setUTCDate(day.getUTCDate()-6);
  return day.toISOString().slice(0,10).replaceAll('-','/');
}

function matchScopeLabel() {
  return model || (brand ? brand + '合计' : '合计');
}

function matchRowLabel(row) {
  if (row.kind === 'model') return row.model;
  return row.kind === 'brand' ? row.brand + '合计' : '总计';
}

function matchHeader(months,weekly) {
  const labels = weekly ? ['产品','WEEK'] : ['品牌','产品'];
  const summary = weekly ? '已确认月份合计' : '有正式成绩的月份平均匹配率';
  return `<thead><tr><th scope="col" class="match-first">${labels[0]}</th><th scope="col" class="match-second">${labels[1]}</th>
    ${months.map((m,i)=>`<th scope="col"${m === state.current_month ? ' class="is-current"' : ''}>${i+1}月</th>`).join('')}
    <th scope="col" class="match-sum" title="${summary}">合计</th>${weekly ? '<th scope="col">计委结论</th>' : ''}</tr></thead>`;
}

function matchScoreTable(report) {
  const {months,rows} = report;
  const counts = new Map();
  for (const row of rows) if (row.kind !== 'total') counts.set(row.brand,(counts.get(row.brand)||0)+1);
  const body = rows.map((row,index)=>{
    const label = matchRowLabel(row);
    let heading = '';
    if (row.kind === 'total') {
      heading = `<th scope="row" colspan="2" class="match-first">${label}</th>`;
    } else {
      if (!index || rows[index-1].brand !== row.brand)
        heading = `<th scope="rowgroup" class="match-first" rowspan="${counts.get(row.brand)}">${esc(row.brand)}</th>`;
      heading += `<th scope="row" class="match-second">${esc(label)}</th>`;
    }
    const cells = row.scores.map((score,i)=>{
      const status = row.statuses[i];
      if (status === 'inactive') return '<td class="match-empty" title="无适用车型">—</td>';
      const actual = row.actuals[i];
      const title = [label,months[i],statusText(status),actual == null ? '' : '实际入库 '+fmt(actual)+' 辆'].filter(Boolean).join(' · ');
      return `<td><button type="button" class="match-score${score == null ? ' match-empty' : ''}" data-match-row="${index}" data-month="${months[i]}"
        aria-label="${esc(title)} · ${pct(score)}" title="${esc(title)}">${pct(score)}</button></td>`;
    }).join('');
    const count = row.scores.filter(value => value != null).length;
    return `<tr class="match-${row.kind}">${heading}${cells}<td class="match-sum" title="${count} 个月的平均匹配率">${pct(matchAverage(row.scores))}</td></tr>`;
  }).join('');
  return `<div class="table-scroll match-scroll" tabindex="0" aria-label="年度计划匹配率">
    <table class="match-table match-scores" aria-label="${matchYear}年车型匹配率">${matchHeader(months,false)}<tbody>${body}</tbody></table></div>`;
}

function matchWeekSources(row) {
  return [...new Set(row.decision_ids.flat())].sort((a,b)=>a-b);
}

function matchWeekTable(report) {
  const {months,weeks,zero_weeks} = report;
  const body = weeks.map((week,index)=>{
    const day = week.business_date;
    const product = index ? '' : `<th scope="rowgroup" class="match-first" rowspan="${weeks.length}"><span>${esc(matchScopeLabel())}</span></th>`;
    const cells = week.plans.map((value,i)=>{
      const distance = (Date.parse(zero_weeks[i]) - Date.parse(day)) / (7*86400000);
      const scored = distance >= 0 && distance <= 13;
      const title = [months[i], scored ? 'W'+distance : '', ...week.decision_ids[i].map(id=>'结论 #'+id)].filter(Boolean).join(' · ');
      return `<td class="${scored ? 'match-window' : ''}${value == null ? ' match-empty' : ''}" title="${esc(title)}">${fmt(value)}</td>`;
    }).join('');
    const sources = matchWeekSources(week).map(matchDecisionButton).join(' ');
    return `<tr>${product}<th scope="row" class="match-second" title="截至 ${day} 24:00">${matchMonday(day)}</th>
      ${cells}<td class="match-sum">${fmt(matchPlanTotal(week.plans))}</td><td class="match-sources">${sources || '—'}</td></tr>`;
  }).join('');
  return `<div class="table-scroll match-scroll" tabindex="0" aria-label="周度计委确认量">
    <table class="match-table match-weeks" aria-label="${matchYear}年周度计委确认量">${matchHeader(months,true)}<tbody>${body}</tbody></table></div>`;
}

function matchDecisionButton(id) {
  return `<button type="button" class="text-button" data-match-decision="${esc(id)}" aria-label="计委结论 #${esc(id)}">#${esc(id)}</button>`;
}

function exportMatchingYear(report) {
  const {months,rows,weeks} = report;
  exportCSV(`计划匹配率_${matchYear}.csv`,['品牌','产品',...months,'合计（平均匹配率）'],[
    ...rows.map(row=>[row.brand,matchRowLabel(row),...[...row.scores,matchAverage(row.scores)].map(v=>v == null ? '' : pct(v))]),
    [],['产品','WEEK',...months,'合计','计委结论'],
    ...weeks.map(week=>[matchScopeLabel(),matchMonday(week.business_date),...week.plans,matchPlanTotal(week.plans),matchWeekSources(week).join('、')])
  ]);
}

async function readMatchingYear(scope, request) {
  try {
    return await api('/api/matching?'+new URLSearchParams(scope));
  } catch (error) {
    // The pre-annual handler validates the absent month even for a year request.
    // Authentication, connectivity and other validation errors must still surface.
    if (error.status !== 400 || error.data?.error !== '月份格式必须为 YYYY-MM。') throw error;
    const isCurrent = ()=>request === activeRequest && page === 'matching';
    if (!isCurrent()) return;
    const {legacyMatching} = await import('./matching-legacy.mjs?v=1');
    return legacyMatching(scope,state,{api,yearMonths,modelGroupKey,productApplies,compareBrands,isCurrent});
  }
}

async function matchingPage() {
  syncProductScope();
  matchYear ||= state.current_month.slice(0,4);
  const request = ++activeRequest;
  const host = $('#app');
  const tools = $('#page-tools');
  for (const button of tools.querySelectorAll('button')) button.disabled = true;
  host.innerHTML = '<div class="loading-state" role="status"><span class="loading-spinner" aria-hidden="true"></span><strong>正在读取匹配率</strong></div>';
  let report;
  try {
    report = await readMatchingYear({year:matchYear,brand,model},request);
  } catch(error) {
    if (request !== activeRequest || page !== 'matching') return;
    clearPageTools();
    host.innerHTML = `<div class="empty-state" role="alert">${esc(error.message)} ${button('重新读取','retry-matching')}</div>`;
    $('[data-action="retry-matching"]').onclick = matchingPage;
    return;
  }
  if (request !== activeRequest || page !== 'matching') return;
  const empty = !report.rows.length;
  tools.innerHTML = `<div class="match-year"><button type="button" data-year-step="-1" aria-label="上一年" ${matchYear==='1900'?'disabled':''}>‹</button>
      <strong>${matchYear}年</strong><button type="button" data-year-step="1" aria-label="下一年" ${matchYear==='2199'?'disabled':''}>›</button></div>
    <div class="toolbar">${button('导出年度报表','export-match-year','secondary small',empty?'disabled':'')}${button('维护入库实绩','edit-receipts','primary small')}</div>`;
  host.innerHTML = pageHeading('matching') + `<section class="card match-report" aria-label="车型匹配率">
    ${empty ? '<div class="empty-state">该年度暂无适用车型</div>' : matchScoreTable(report)}
    </section>${empty ? '' : `<section class="card match-report"><div class="panel-head"><h2>周度计委确认量（辆）</h2>
      <span class="match-key">14周计分区间</span></div>${matchWeekTable(report)}</section>`}`;
  for (const control of $$('[data-year-step]',tools)) control.onclick = async ()=>{
    matchYear = String(Number(matchYear)+Number(control.dataset.yearStep));
    await matchingPage();
    if (page === 'matching') $(`[data-year-step="${control.dataset.yearStep}"]`)?.focus({preventScroll:true});
  };
  $('[data-action="export-match-year"]',tools).onclick = ()=>exportMatchingYear(report);
  const scores = $('.match-scores',host);
  if (scores) scores.onclick = event=>{
    const cell = event.target.closest('[data-match-row]');
    if (cell) openMatchDetail(report.rows[cell.dataset.matchRow],cell.dataset.month);
  };
}

async function openMatchDetail(row,month) {
  const request = ++activeRequest;
  const scope = {brand:row.brand || brand,model:row.model || model};
  const params = new URLSearchParams({month,...scope});
  let d;
  try {
    d = await api('/api/matching?'+params);
  } catch(error) {
    if (request === activeRequest && page === 'matching') toast(error.message,true);
    return;
  }
  if (request !== activeRequest || page !== 'matching') return;
  const title = [scope.brand,scope.model].filter(Boolean).join(' · ') || '总计';
  const receiptAttrs = `data-month="${month}" data-brand="${esc(scope.brand)}" data-model="${esc(scope.model)}"`;
  openDialog(`<div class="match-detail"><h2>${esc(title)} · ${shortMonth(month)} <span>匹配率 ${pct(d.score)}</span></h2>
    <div class="match-detail-info"><span>实际入库量 <strong>${fmt(d.actual)}</strong> 辆</span>
      <span>${esc([statusText(d.actual_status),d.actual_source].filter(Boolean).join(' · '))}</span><span>计委结论 ${d.complete_weeks} / 14 周</span></div>
    <div class="table-scroll" tabindex="0" aria-label="匹配率计算明细"><table class="detail-table"><thead><tr>
      <th>提前周次</th><th>取数日（24点）</th><th>计委结论</th><th class="number">计委确认量</th><th class="number">实际入库量</th>
      <th class="number">单周匹配率</th><th class="number">权重</th><th class="number">加权贡献</th><th>状态</th></tr></thead>
      <tbody>${d.rows.map(r=>`<tr><td>W${r.week}</td><td>${r.business_date}</td><td>${r.decision_ids.map(matchDecisionButton).join(' ') || '—'}</td>
        <td class="number">${fmt(r.plan)}</td><td class="number">${fmt(r.actual)}</td><td class="number">${pct(r.match)}</td>
        <td class="number">${fmt(r.weight*100)}%</td><td class="number">${r.contribution==null?'—':r.contribution.toFixed(2)+' pp'}</td>
        <td>${esc(statusText(r.status))}</td></tr>`).join('')}</tbody></table></div>
    <div class="dialog-actions">${button('导出考核明细','export-match')}${button('维护入库实绩','edit-receipts','primary',receiptAttrs)}</div></div>`);
  $('[data-action="export-match"]').onclick = ()=>exportCSV(`匹配率_${title}_${month}.csv`,
    ['提前周次','业务日期','计委结论编号','计委确认量','实际入库量','匹配率%','权重','贡献百分点','状态'],
    d.rows.map(r=>[r.week,r.business_date,r.decision_ids.join('、'),r.plan,r.actual,r.match,r.weight,r.contribution,statusText(r.status)]));
}
