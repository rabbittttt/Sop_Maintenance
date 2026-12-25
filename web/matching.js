/* Annual matching uses the same model scopes and Sunday cutoffs as the monthly detail. */
const DEFAULT_MATCH_YEAR = '2027';
let matchYear = '';
let matchMetric = 'scores';

function defaultMatchYear() {
  const currentYear = state.current_month?.slice(0, 4) || '';
  return currentYear > DEFAULT_MATCH_YEAR ? currentYear : DEFAULT_MATCH_YEAR;
}

function defaultReceiptMonth() {
  const year = matchYear || defaultMatchYear();
  const last = shift(state.current_month,-1);
  if (last.slice(0,4) === year) return last;
  return year + (year < last.slice(0,4) ? '-12' : '-01');
}

function matchAnnualScore(row) {
  if (row.annual_score !== undefined) return row.annual_score;
  // Older services only return the monthly scores and receipt quantities.
  let weighted = 0, total = 0;
  row.scores.forEach((score,i)=>{
    const quantity = row.actuals[i];
    if (score == null || !quantity) return;
    weighted += score * quantity;
    total += quantity;
  });
  return total ? weighted / total : null;
}

function matchQuantityTotal(values) {
  const known = values.filter(value => value != null);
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
  const summary = weekly ? '合计' : matchMetric === 'scores' ? '年度匹配率' : '累计入库';
  const label = weekly ? '周起始日' : '<button type="button" class="model-name" data-match-all><span>品牌 / 车型</span></button>';
  return `<thead><tr><th scope="col" class="match-first">${label}</th>
    ${months.map(m=>`<th scope="col" class="${m===state.current_month?'is-current':m<state.current_month?'is-past':''}">${shortMonth(m)}</th>`).join('')}
    <th scope="col" class="match-sum">${summary}</th>${weekly ? '<th scope="col">计委结论</th>' : ''}</tr></thead>`;
}

// Older annual responses and the local fallback require every model for a receipt total.
function fillLegacyReceiptTotals({months,rows}) {
  const models = rows.filter(row=>row.kind==='model');
  for (const row of rows) {
    if (row.kind==='model' || row.partial_actuals) continue;
    const members = models.filter(m=>row.kind==='total' || m.brand===row.brand);
    row.partial_actuals = {};
    months.forEach((month,i)=>{
      if (row.actuals[i]!=null) return;
      const active = members.filter(m=>m.statuses[i]!=='inactive');
      const known = active.map(m=>m.actuals[i]).filter(value=>value!=null);
      if (!known.length) return;
      row.actuals[i] = matchQuantityTotal(known);
      if (known.length < active.length) row.partial_actuals[month] = {filled:known.length,total:active.length};
    });
  }
}

function matchReceiptCoverage(row,month) {
  const partial = row.partial_actuals?.[month];
  return partial ? `已录入 ${partial.filled}/${partial.total} 个车型` : '';
}

function matchSummary(row) {
  const count = row[matchMetric].filter(v=>v != null).length;
  return matchMetric === 'scores'
    ? {value:pct(matchAnnualScore(row)), label:'年度匹配率', note:`${count} 个月已计分`}
    : {value:fmt(matchQuantityTotal(row.actuals)), label:'累计入库', note:`${count} 个月已录入`, unit:count?' 辆':''};
}

function matchScoreTable({months,rows}) {
  // Keep the API row index for drill-down even though brands precede their models here.
  const groups = new Map();
  rows.forEach((row,i)=>{
    if (!groups.has(row.brand)) groups.set(row.brand,[]);
    const group = groups.get(row.brand);
    if (row.kind === 'model') group.push(i);
    else group.unshift(i);
  });
  const scoring = matchMetric === 'scores';
  const body = [...groups.values()].flat().map(index=>{
    const row = rows[index], label = matchRowLabel(row);
    const editable = !scoring && access.canWrite && row.kind==='model' &&
      allProducts().some(p=>!p.read_only && p.brand===row.brand && p.model===row.model);
    const heading = row.kind === 'brand'
      ? `<button type="button" class="model-name" data-match-brand="${esc(row.brand)}"><span>${esc(row.brand)}</span></button>`
      : esc(label);
    const cells = row[matchMetric].map((value,i)=>{
      const status = row.statuses[i];
      if (status === 'inactive') return '<td class="match-empty" title="无适用车型">—</td>';
      const actual = row.actuals[i];
      const coverage = matchReceiptCoverage(row,months[i]);
      const title = [label,months[i],coverage || statusText(status),actual == null ? '' : '实际入库 '+fmt(actual)+' 辆',
        row.scores[i] == null ? '' : '匹配率 '+pct(row.scores[i])].filter(Boolean).join(' · ');
      const edit = editable ? `data-action="edit-receipts" data-brand="${esc(row.brand)}" data-model="${esc(row.model)}"` : '';
      return `<td><button type="button" class="match-score${value == null ? ' match-empty' : !scoring && coverage ? ' match-partial' : ''}" data-match-row="${index}" data-month="${months[i]}" ${edit}
        aria-label="${esc(title)}" title="${esc(title)}">${scoring?pct(value):fmt(value)}</button></td>`;
    }).join('');
    const sum = matchSummary(row);
    return `<tr class="match-${row.kind}" data-brand="${esc(row.brand)}">
      <th scope="row" class="match-first">${heading}</th>${cells}<td class="match-sum" title="${sum.note}">${sum.value}</td></tr>`;
  }).join('');
  return `<table class="match-table match-scores" aria-label="${matchYear}年${scoring?'计划匹配率':'实际入库量（辆）'}">${matchHeader(months,false)}<tbody>${body}</tbody></table>`;
}

function bindMatchReport(host,report) {
  const scroller = $('.match-scroll',host), meta = $('.sheet-meta',host), collapsed = new Set();
  const total = report.rows.find(row=>row.kind==='total');
  const syncGroups = ()=>{
    const all = $('[data-match-all]',host);
    all.setAttribute('aria-expanded',!collapsed.size);
    all.title = collapsed.size ? '展开全部车型' : '收起全部车型';
    for (const btn of $$('[data-match-brand]',host)) btn.setAttribute('aria-expanded',!collapsed.has(btn.dataset.matchBrand));
    for (const tr of $$('.match-model',host)) tr.hidden = collapsed.has(tr.dataset.brand);
  };
  const redraw = ()=>{
    for (const btn of $$('[data-match-metric]',host)) btn.setAttribute('aria-pressed',btn.dataset.matchMetric===matchMetric);
    if (matchMetric === 'weeks') {
      meta.innerHTML = `<span class="match-scope">${esc(model||brand||'全部品牌')}</span><span>单位（辆）</span>
        <span class="match-key">14 周计分区间</span>`;
      scroller.innerHTML = matchWeekTable(report);
      return;
    }
    const sum = matchSummary(total);
    meta.innerHTML = `<span>${sum.label} <strong>${sum.value}${sum.unit||''}</strong></span><span>${sum.note}</span>`;
    scroller.innerHTML = matchScoreTable(report);
    syncGroups();
  };
  host.onclick = event=>{
    const btn = event.target.closest('button');
    if (!btn) return;
    const {matchBrand,matchMetric:metric,matchRow,month} = btn.dataset;
    if (metric && metric !== matchMetric) {
      matchMetric = metric;
      redraw();
    } else if (btn.hasAttribute('data-match-all')) {
      if (collapsed.size) collapsed.clear();
      else for (const row of report.rows) if (row.kind==='brand') collapsed.add(row.brand);
      syncGroups();
    } else if (matchBrand != null) {
      if (!collapsed.delete(matchBrand)) collapsed.add(matchBrand);
      syncGroups();
    } else if (matchRow != null && !btn.dataset.action) openMatchDetail(report.rows[matchRow],month,report.decisions);
  };
  redraw();
}

function matchWeekDistance(day, zeroWeek) {
  return (Date.parse(zeroWeek) - Date.parse(day)) / (7 * 86400000);
}

function isScoredMatchWeek(day, zeroWeek) {
  const distance = matchWeekDistance(day, zeroWeek);
  return distance >= 0 && distance <= 13;
}

function matchWeekSources(row, zeroWeeks) {
  const ids = row.decision_ids.filter((_, i) => !zeroWeeks || isScoredMatchWeek(row.business_date, zeroWeeks[i]));
  return [...new Set(ids.flat())].sort((a, b) => a - b);
}

function matchMeetings(ids,decisions) {
  // A meeting can be saved in several batches, with different models in each record.
  const groups=new Map();
  for (const id of new Set(ids)) {
    const item=decisions?.[id];
    const key=item?.period && item.level ? committeeBatchKey(item) : '#'+id;
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key).push(id);
  }
  return [...groups.values()].map(records=>{
    const id=records.find(id=>decisions?.[id]?.meeting_date) ?? records[0];
    return {id,records,...matchDecisionLabel(id,decisions,records)};
  });
}

function matchDecisionLabel(id,decisions,records) {
  const item=decisions?.[id];
  if (!item) return {label:'计委结论',detail:`计委结论 #${id}`};
  const day=item.meeting_date || item.recorded_at?.slice(0,10);
  const date=day ? day.replaceAll('-','/')+(item.meeting_date?'':' 录入') : '决议日待补';
  const name=committeeLevelLabel(item.level,item.brand);
  const label=`${date} · ${name} 第${item.meeting_no??1}次`;
  const detail=[label,item.period && item.period+' 期',!item.meeting_date && day && '决议日待补',records.map(n=>'#'+n).join('、')].filter(Boolean).join(' · ');
  return {label,detail};
}

function matchDecisionLinks(ids,decisions) {
  return matchMeetings(ids,decisions).map(({id,records,label,detail})=>{
    return `<button type="button" class="text-button" data-match-decision="${esc(id)}" title="${esc(detail)}"
      aria-label="${esc(detail)}">${esc(label)}${records.length===1?` <span>#${esc(id)}</span>`:''}</button>`;
  }).join('') || '—';
}

function matchDecisionText(ids,decisions) {
  return matchMeetings(ids,decisions).map(meeting=>meeting.detail).join('、');
}

function matchWeekTable(report) {
  const {months,weeks,zero_weeks,decisions} = report;
  const body = weeks.map(week=>{
    const day = week.business_date;
    const cells = week.plans.map((value,i)=>{
      const distance = matchWeekDistance(day, zero_weeks[i]);
      const scored = distance >= 0 && distance <= 13;
      const confirmed=week.confirmed_counts?.[i], total=report.model_counts?.[i];
      const partial=value!=null && confirmed<total;
      const coverage=partial?`已确认 ${confirmed}/${total} 个车型`:'';
      const title = [months[i], scored ? 'W'+distance : '', coverage, matchDecisionText(week.decision_ids[i],decisions)].filter(Boolean).join(' · ');
      return `<td class="${scored ? 'match-window' : ''}${value == null ? ' match-empty' : partial ? ' match-partial' : ''}" title="${esc(title)}">${fmt(value)}</td>`;
    }).join('');
    const sources = matchDecisionLinks(matchWeekSources(week, zero_weeks), decisions);
    return `<tr><th scope="row" class="match-first match-second" title="截至 ${day} 24:00">${matchMonday(day)}</th>
      ${cells}<td class="match-sum">${fmt(matchQuantityTotal(week.plans))}</td><td class="match-sources">${sources}</td></tr>`;
  }).join('');
  return `<table class="match-table match-weeks" aria-label="${matchYear}年周度计委确认量（辆）">${matchHeader(months,true)}<tbody>${body}</tbody></table>`;
}

function exportMatchingYear(report) {
  const {months,rows,weeks,zero_weeks} = report;
  exportCSV(`计划匹配率_${matchYear}.csv`,['品牌','产品',...months,'年度匹配率（按实际入库量加权）'],[
    ...rows.map(row=>[row.brand,matchRowLabel(row),...[...row.scores,matchAnnualScore(row)].map(v=>v == null ? '' : pct(v))]),
    [],['产品','WEEK',...months,'合计','计委结论'],
    ...weeks.map(week=>[matchScopeLabel(),matchMonday(week.business_date),...week.plans,matchQuantityTotal(week.plans),matchDecisionText(matchWeekSources(week, zero_weeks), report.decisions)]),
    [],['品牌','车型',...months,'累计入库（辆）'],
    ...rows.map(row=>[row.brand,matchRowLabel(row),...row.actuals,matchQuantityTotal(row.actuals)])
  ]);
}

async function readMatchingYear(scope, request) {
  let report;
  try {
    report = await api('/api/matching?'+new URLSearchParams(scope));
  } catch (error) {
    // The pre-annual handler validates the absent month even for a year request.
    // Authentication, connectivity and other validation errors must still surface.
    if (error.status !== 400 || error.data?.error !== '月份格式必须为 YYYY-MM。') throw error;
    const isCurrent = ()=>request === activeRequest && page === 'matching';
    if (!isCurrent()) return;
    const {legacyMatching} = await import('./matching-legacy.mjs?v=committee-plans-1');
    return legacyMatching(scope,state,{api,yearMonths,modelGroupKey,isModelPlan,productApplies,compareBrands,isCurrent});
  }
  // Older annual responses only carry IDs. Read their meeting list once for the whole report.
  if (!report.decisions && report.weeks.some(week=>week.decision_ids.some(ids=>ids.length))) {
    const {items}=await api('/api/committee-decisions');
    report.decisions=Object.fromEntries(items.map(item=>[item.id,item]));
  }
  return report;
}

async function matchingPage() {
  syncProductScope();
  matchYear ||= defaultMatchYear();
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
  fillLegacyReceiptTotals(report);
  const empty = !report.rows.length;
  tools.innerHTML = `<div class="match-year"><button type="button" data-year-step="-1" aria-label="上一年" ${matchYear==='1900'?'disabled':''}>‹</button>
      <strong>${matchYear}年</strong><button type="button" data-year-step="1" aria-label="下一年" ${matchYear==='2199'?'disabled':''}>›</button></div>
    <div class="toolbar plan-actions">${button(planToolIcon('export')+'导出年度报表','export-match-year','small',empty?'disabled':'')}${button(planToolIcon('edit')+'数据补录','edit-receipts','primary small')}</div>`;
  host.innerHTML = pageHeading('matching') + (empty
    ? '<section class="card empty-state">该年度暂无适用车型</section>'
    : `<section class="card match-report" aria-label="计划匹配率年报">
        <div class="panel-head">
          <div role="group" aria-label="年度指标" class="segmented">
            <button type="button" data-match-metric="scores">计划匹配率</button>
            <button type="button" data-match-metric="actuals">实际入库量</button>
            <button type="button" data-match-metric="weeks">周度计委确认量</button>
          </div>
          <div class="sheet-meta" aria-live="polite"></div>
        </div>
        <div class="table-scroll match-scroll" tabindex="0" aria-label="年度报表"></div>
      </section>`);
  for (const control of $$('[data-year-step]',tools)) control.onclick = async ()=>{
    matchYear = String(Number(matchYear)+Number(control.dataset.yearStep));
    await matchingPage();
    if (page === 'matching') $(`[data-year-step="${control.dataset.yearStep}"]`)?.focus({preventScroll:true});
  };
  $('[data-action="export-match-year"]',tools).onclick = ()=>exportMatchingYear(report);
  if (!empty) bindMatchReport($('.match-report',host),report);
}

function matchChart({rows,actual}) {
  const known = rows.filter(r=>r.plan != null);
  if (!known.length && actual == null) return '';
  const max = Math.max(1,actual ?? 0,...known.map(r=>r.plan));
  const height = value=>100*value/max+'%';
  const line = actual == null ? '' : `<span class="match-actual-line" style="bottom:${height(actual)}"></span>`;
  const bars = rows.map(({week,plan,status})=>{
    const label = plan == null ? statusText(status) : fmt(plan)+' 辆';
    return `<div class="match-bar-slot" title="W${week} · ${esc(label)}">
      ${plan == null ? '' : `<span class="match-bar" style="height:${height(plan)}"></span>`}
      <span class="match-bar-value">${fmt(plan)}</span><span class="match-bar-week">W${week}</span></div>`;
  }).join('');
  return `<div class="match-chart" role="img" aria-label="14 周计委确认量与实际入库量对比">
    <div class="match-plot">${bars}${line}</div></div>`;
}

async function openMatchDetail(row,month,annualDecisions) {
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
  const cutoff = d.zero_week || d.rows.find(r=>r.week===0)?.business_date;
  const missing = d.rows.filter(r=>r.status==='missing_decision').length;
  const decisions=d.decisions ?? annualDecisions;
  const coverage = d.actual==null ? matchReceiptCoverage(row,month) : '';
  const reported = coverage ? row.actuals[Number(month.slice(-2))-1] : d.actual;
  openDialog(`<div class="match-detail"><h2>${esc(title)} · ${shortMonth(month)} <span>匹配率 ${pct(d.score)}</span></h2>
    <div class="match-detail-info sheet-meta">
      <span class="match-key">计委确认量（辆） <strong>${d.complete_weeks} / 14 周</strong></span>
      <span class="match-key match-actual-key">实际入库 <strong>${fmt(reported)}</strong> 辆</span>
      <span>${esc(coverage || statusText(d.actual_status))}${d.actual_source==='SOP入库'?' · SOP入库':''}</span>
      ${cutoff?`<span>W0 截止日 ${esc(cutoff)}</span>`:''}
      ${missing?`<span class="badge warn">缺 ${missing} 周计委结论</span>`:''}</div>
    ${matchChart(d)}
    <div class="table-scroll" tabindex="0" aria-label="匹配率计算明细"><table class="detail-table"><thead><tr>
      <th>提前周次</th><th class="number">计委确认量</th><th class="number">实际入库量</th><th class="number">单周匹配率</th>
      <th class="number">周权重</th><th class="number">加权贡献（百分点）</th><th>取数日（24点）</th><th>计委结论</th><th>状态</th></tr></thead>
      <tbody>${d.rows.map(r=>`<tr><td>W${r.week}</td><td class="number">${fmt(r.plan)}</td>
        <td class="number">${fmt(r.actual)}</td><td class="number">${pct(r.match)}</td>
        <td class="number">${fmt(r.weight*100)}%</td><td class="number">${r.contribution==null?'—':r.contribution.toFixed(2)}</td>
        <td>${r.business_date}</td><td class="match-sources">${matchDecisionLinks(r.decision_ids,decisions)}</td><td>${esc(statusText(r.status))}</td></tr>`).join('')}</tbody></table></div>
    <div class="dialog-actions">${button('导出考核明细','export-match')}${button('维护入库实绩','edit-receipts','primary',receiptAttrs)}</div></div>`);
  $('[data-action="export-match"]').onclick = ()=>exportCSV(`匹配率_${title}_${month}.csv`,
    ['提前周次','业务日期','计委结论编号','计委确认量','实际入库量','匹配率%','周权重','贡献百分点','状态','计委结论'],
    d.rows.map(r=>[r.week,r.business_date,r.decision_ids.join('、'),r.plan,r.actual,r.match,r.weight,r.contribution,statusText(r.status),matchDecisionText(r.decision_ids,decisions)]));
}
