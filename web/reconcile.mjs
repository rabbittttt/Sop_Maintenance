import {
  difficultyLabel, difficultySummary, difficultyDialog, difficultyMetrics, difficultyValue, lockDate, lockFileTime, planVersion,
} from './lock-progress.mjs?v=sop-plan-source-1';

const ROOT = '/api/reconcile';
const PAGE_SIZE = 100;
const statusNames = {pending:'待确认', confirmed:'已确认', excluded:'已排除'};
const sourceNames = {excel:'Excel', text:'消息', image:'截图', shared:'共享 Excel'};
const targetLevels = {summary:'汇总车型', model:'单代际', generation:'单代际', version:'版本'};
const legacyStockFields = ['opening_stock', 'locked_orders', 'adjustments', 'closing_stock'];
const forecastResults = ['official_forecast_bias', 'rep_forecast_bias'];
const observedMetrics = ['sop_plan', 'rep_forecast', 'demand_plan', 'locked_orders'];
const businessAlertViews = {
  plan_change_large:'change', demand_plan_deviation:'forecast', forecast_bias_large:'forecast',
  supply_actual_shortfall:'supply',
};
const issueViews = {...businessAlertViews, supply_gap:'supply', balance_mismatch:'supply'};
const issueCategories = {risk:'业务风险', missing:'待补数据', quality:'数据质量'};
const categoryOf = issue => issue.category || (Object.hasOwn(issueViews, issue.type) ? 'risk' : 'quality');
const severity = issue => ({risk:'rec-issue-severe', missing:'rec-issue-missing', quality:'rec-issue-warn'})[categoryOf(issue)];
const planComparisons = [
  ['two_months_prior_l1', '两个月前一级计委'],
  ['previous_month_l1', '上月一级计委'],
  ['current_month_latest', '本月最近一次计委'],
];
const difficultyFormula = plan => '剩余日均所需 = max(' + plan + ' − 截至完整日累计交车锁单量, 0) ÷ 剩余天数';
const latestPlanLabel = '取数时的 SOP 计划量';
const latestVersion = '截至取数日，同一范围按资料日期取最新确认版。无日期的记录保留核对';
const basisLabels = {
  sop_plan:latestVersion, demand_plan:latestVersion, rep_forecast:latestVersion,
  locked_orders:latestVersion, supply_plan:latestVersion, supply_actual:latestVersion,
  inbound_actual:'取数时已确认的当月入库实绩，不按资料日期选版', monthly_stock:'业务月最后一天 24:00 的结存，取截至取数日最新确认版',
  plan_difficulty:'所需日均对比近期日均 · 月结差额', locked:'月初至完整截至日',
  gap:'计划量 − 累计锁单', remaining_days:'截至日次日至月末',
  required_daily:'未达量 ÷ 剩余天数', avg7:'截至完整日往前连续 7 天锁单 ÷ 7', avg28:'截至完整日往前连续 28 天锁单 ÷ 28',
  projection:'近 7 天与 28 天日均外推',
};
const forecastPrefix = rule => rule?.basis === 'pre_month_snapshot' ? '上月末 24:00 冻结的' :
  rule?.basis === 'pre_month_weekly' ? '月前周报的' : '';
const resultViews = {
  change: {label:'计划量改动', metrics:['sop_plan']},
  difficulty: {label:difficultyLabel, metrics:['sop_plan', 'locked_orders']},
  forecast: {label:'销量预测偏差', metrics:['demand_plan', 'rep_forecast', 'locked_orders']},
  supply: {label:'计划与供应', metrics:['sop_plan', 'supply_plan', 'supply_actual', 'inbound_actual', 'monthly_stock']},
};
const path = id => ROOT + '/' + encodeURIComponent(id);

// One adopted total may be made up of several batches with different version dates.
function adoptedSlices(series) {
  const used = new Set(series?.record_ids || []);
  return (series?.slices || []).filter(item => used.size
    ? item.record_ids?.some(id => used.has(id)) : series.as_of && series.as_of === item.as_of);
}

function versionDate(group, key, usePlanPage = false) {
  if (key === 'inbound_actual') return '取数时已确认的实绩，不按资料日期选版';
  if (key === 'sop_plan' && group.restored_plan && group.opening?.cutoff) return '冻结于 ' + group.opening.cutoff;
  const series = group.time_slices?.[key];
  if (usePlanPage && key === 'sop_plan' && group.current_sop_record_id) {
    const source = series?.slices?.find(item => item.record_ids?.includes(group.current_sop_record_id));
    return source?.as_of || '日期未注明';
  }
  if (series?.as_of) return series.as_of;
  const dates = new Set(adoptedSlices(series).map(item => item.as_of || '日期未注明'));
  return [...dates].join('、') || (group.values?.[key] == null ? '无可用数值' : '日期未留存');
}

function closingSupply(group) {
  const closing = group.alert_inputs?.month_end_supply_plan;
  return closing && group.values?.supply_actual != null && closing.quantity !== group.values?.supply_plan ? closing : null;
}

function missingForInputs(issue, inputs, labels) {
  if (issue.type !== 'missing_data') return issue;
  const keys = issue.related_metrics || issue.missing_metrics || [];
  const relevant = keys.filter(k => inputs.has(k));
  if (!relevant.length || relevant.length === keys.length) return issue;
  const note = issue.forecast_notes?.[relevant[0]];
  if (note) return {...issue, title:note[0], detail:note[1] + '。'};
  if (issue.view === 'forecast') return issue;
  const names = relevant.map(k => issue.missing_labels?.[k] || labels[k]).join('、');
  return {...issue, title:'缺少' + names, detail:'截至取数时缺少' + names + '。', missing_metrics:relevant};
}

// Row warnings cover the whole month. A cell only links to its own inputs.
function relatedIssues(issues, key, group, {formulas, evidence, labels}) {
  const inputs = new Set([key, ...(formulas[key]?.terms || []).map(term => term.slice(1))]);
  if (key === 'supply_plan' && !closingSupply(group)) inputs.add('month_end_supply_plan');
  return issues.filter(issue => {
    if (issue.type === 'supply_actual_shortfall') return inputs.has('month_end_supply_plan') || key === 'supply_actual';
    if (issue.type === 'supply_gap') return key === 'supply_gap' || formulas.supply_gap?.terms.some(t => t.slice(1) === key);
    if (issue.type === 'lock_lag') return inputs.has('locked_orders');
    if (issue.type === 'source_date_gap' && issue.view === 'supply') return ['sop_plan','supply_plan','supply_gap'].includes(key);
    if (issue.type === 'forecast_disagreement') return key === 'demand_plan' || key === 'rep_forecast';
    const related = issue.related_metrics || issue.missing_metrics;
    if (related?.length) {
      if (forecastResults.includes(key) && related.some(metric => forecastResults.includes(metric))) return related.includes(key);
      return related.some(metric => inputs.has(metric));
    }
    if (issue.view === 'forecast' && issue.type === 'missing_data') {
      return ['demand_plan','rep_forecast'].some(k => inputs.has(k) && group.opening?.values?.[k] == null);
    }
    const records = (issue.record_ids || []).flatMap(id => evidence.get(id) || []);
    if (!issue.view && records.length) return records.some(record => inputs.has(record.metric));
    if (issue.view === 'supply') return ['sop_plan','supply_plan','supply_actual','supply_gap','month_end_supply_plan'].includes(key);
    return true;
  }).map(issue => missingForInputs(issue, inputs, labels));
}

export function createReconcilePage({
  host, tools, api, serviceFetch, openDialog, closeDialog, toast, esc, fmt, dateText,
  isActive, getOwner, canWrite:serviceWritable, rememberOwner, isOwnerLocked = () => false,
  syncRevisions = () => {},
}) {
  let rounds = [], weekly = [], monthly = [], manual = [], currentMonth = '', currentDate = '', detail = null;
  let selectedReport = 'workspace', selectedBrand = '';
  let view = 'results', status = 'pending', resultFilter = 'change', sourceFilter = '', resultTarget = '', resultMonth = '';
  let onlyIssues = false, issueCategory = '', showEmpty = false, basisOpen = false, cellEntries = [], cellContext = null;
  let request = 0, pageNumber = 0, selectedRecords = new Set();
  let nextDraftCheck = 0, checkingDraft = false;
  const beijingDay = () => Math.floor((Date.now() + 8 * 3600000) / 86400000);
  let progressDay = beijingDay();

  const canWrite = () => selectedReport === 'workspace' && serviceWritable();
  const option = (value, label, chosen) =>
    '<option value="' + esc(value) + '"' + (String(value) === String(chosen) ? ' selected' : '') + '>' + esc(label) + '</option>';
  const action = (key, label, {id='', primary=false, write=false, disabled=false, title='', cls=''}={}) =>
    '<button type="button" class="button small' + (primary ? ' primary' : '') + (cls ? ' ' + cls : '') +
    '" data-rec="' + esc(key) + '"' + (id ? ' data-id="' + esc(id) + '"' : '') +
    (title ? ' title="' + esc(title) + '"' : '') + (disabled || (write && !canWrite()) ? ' disabled' : '') + '>' + esc(label) + '</button>';
  const statusBadge = (value, blocked) => '<span class="badge ' +
    (value === 'pending' ? (blocked ? 'warn' : 'neutral') : value === 'confirmed' ? 'good' : 'neutral') + '">' +
    esc(value === 'pending' ? (blocked ? '待补全' : '可确认') : statusNames[value]) + '</span>';
  const cell = value => '<td>' + esc(value ?? '—') + '</td>';
  const numericCell = value => '<td class="rec-number">' + esc(fmt(value)) + '</td>';
  const date = value => value ? dateText(value) : '—';
  function captureTime() {
    if (!detail.baseline_at) return '取数时间未留存';
    const label = selectedReport === 'workspace' ? '本次取数' : isMonthly() && detail.status !== 'final' ? '草案取数' :
      selectedReport.includes('/') ? '批次取数' : 'SOP 基准时间';
    return label + ' ' + date(detail.baseline_at) + '（北京时间）';
  }
  const roundPath = () => ROOT + '/' + selectedReport.split('/').map(encodeURIComponent).join('/');
  const isMonthly = () => selectedReport.startsWith('monthly/');
  const comparesLocks = () => view === 'results' && ['difficulty', 'forecast'].includes(resultFilter);
  function comparisonMonth() {
    const current = currentMonth || currentDate?.slice(0, 7) || new Date(beijingDay() * 86400000).toISOString().slice(0, 7);
    const frozen = selectedReport === 'workspace' ? null : (detail?.month_of || detail?.baseline_at || detail?.created_at)?.slice(0, 7);
    return frozen && frozen < current ? frozen : current;
  }
  function inPeriod(row) {
    return comparesLocks() ? /^\d{4}-\d{2}$/.test(row.period) && row.period <= comparisonMonth() : !row.comparison_only;
  }
  function issueViewFor(issue) {
    if (issue.view === 'forecast_live') return 'forecast';
    if (issue.view && Object.hasOwn(resultViews, issue.view)) return issue.view;
    return issueViews[issue.type];
  }
  const canFinalize = () => isMonthly() && detail?.status === 'pending' && !!detail.review_token && serviceWritable();
  const clearSelection = () => { pageNumber = 0; selectedRecords = new Set(); };
  function showSelection() {
    const count = host.querySelector('[data-rec-selected-count]');
    if (count) count.textContent = '已选 ' + selectedRecords.size;
    for (const button of host.querySelectorAll('[data-rec="confirm-selected"], [data-rec="exclude-selected"], [data-rec="clear-selection"]')) {
      button.disabled = !canWrite() || !selectedRecords.size;
    }
    const pageToggle = host.querySelector('[data-rec="select-page"]');
    const checks = [...host.querySelectorAll('[data-rec-select]')];
    if (pageToggle) pageToggle.textContent = checks.length && checks.every(check => check.checked) ? '取消本页' : '全选本页';
  }

  function emptyState(label, control = '', hint = '') {
    return '<div class="empty-state rec-empty"><strong>' + esc(label) + '</strong>' +
      (hint ? '<span>' + esc(hint) + '</span>' : '') + control + '</div>';
  }

  async function download(url, fallbackName, control) {
    control.disabled = true;
    try {
      const response = await serviceFetch(url);
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error || '下载失败，请重试');
      }
      const filename = response.headers.get('Content-Disposition')?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
      const objectUrl = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = filename ? decodeURIComponent(filename) : fallbackName;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 10000);
    } finally {
      control.disabled = false;
    }
  }

  function table(headers, rows, emptyLabel, {pinActions = false} = {}) {
    const body = rows.length ? rows.join('') : '<tr><td class="empty-state compact" colspan="' +
      headers.length + '">' + esc(emptyLabel) + '</td></tr>';
    return '<div class="table-scroll" tabindex="0"><table class="rec-table' + (pinActions ? ' rec-table-actions' : '') +
      '"><thead><tr>' + headers.map(header => '<th scope="col">' + esc(header) + '</th>').join('') +
      '</tr></thead><tbody>' + body + '</tbody></table></div>';
  }

  function visiblePage(records) {
    const lastPage = Math.max(0, Math.ceil(records.length / PAGE_SIZE) - 1);
    pageNumber = Math.min(pageNumber, lastPage);
    return records.slice(pageNumber * PAGE_SIZE, (pageNumber + 1) * PAGE_SIZE);
  }

  function pager(count) {
    const pages = Math.max(1, Math.ceil(count / PAGE_SIZE));
    if (pages <= 1) return '';
    return '<div class="table-footer rec-pager"><span>' + (pageNumber + 1) + ' / ' + pages + '</span><div>' +
      (pageNumber > 0 ? action('previous', '上一页') : '') +
      (pageNumber + 1 < pages ? action('next', '下一页') : '') + '</div></div>';
  }

  function brandScope() {
    // Older snapshots stored "brand model · version" without a separate brand field.
    const brands = new Map(detail.targets.map(target =>
      [target.id, target.brand || target.label?.match(/^(\S+)\s+/)?.[1] || '']));
    const choices = [...new Set(brands.values())].filter(Boolean);
    if (!choices.includes(selectedBrand)) selectedBrand = '';
    const picker = '<label class="field inline-field">品牌<select data-rec-change="brand">' +
      option('', '全部品牌', selectedBrand) + choices.map(name => option(name, name, selectedBrand)).join('') +
      '</select></label>';
    const matches = row => !selectedBrand || brands.get(row.target_id) === selectedBrand;
    if (!selectedBrand) return {picker, matches, records:detail.records, sources:detail.sources};
    const records = detail.records.filter(matches);
    const ids = new Set(records.map(record => record.source_id));
    return {picker, matches, records, sources:detail.sources.filter(source => ids.has(source.id))};
  }

  function sourcesTable({records, sources}) {
    const counts = new Map();
    for (const record of records) {
      const count = counts.get(record.source_id) || {total:0, pending:0};
      count.total++;
      if (record.status === 'pending') count.pending++;
      counts.set(record.source_id, count);
    }
    const byId = new Map(detail.sources.map(source => [source.id, source]));
    const rows = visiblePage(sources).map(source => {
      const count = counts.get(source.id) || {total:0, pending:0};
      const previous = byId.get(source.previous_id);
      const name = '<td><strong>' + esc(source.name) + '</strong>' +
        (previous ? '<small>上版 ' + esc(previous.name) + ' · ' + esc(date(previous.created_at)) + '</small>' : '') + '</td>';
      return '<tr>' + name + cell(sourceNames[source.type] || source.type) +
        cell(source.as_of || '—') + cell(date(source.created_at)) + cell(source.owner || '—') + numericCell(count.total) +
        '<td class="rec-number">' + (count.pending ? action('source-pending', '核对 ' + count.pending + ' 条', {id:source.id}) : '0') +
        '</td><td>' + action('source', '查看原始资料', {id:source.id}) + '</td></tr>';
    });
    return table(['资料名称', '类型', '资料日期', '导入时间', '操作人', '记录数', '待确认', '操作'], rows, '暂无资料', {pinActions:true}) +
      pager(sources.length);
  }

  function inbox(scope) {
    return {content:detail?.sources.length ? sourcesTable(scope) : emptyState('暂无导入资料', '',
      '点击右上角「资料导入」，可导入 Excel、消息、截图或旧版备份；识别出的记录先进入待确认。')};
  }

  function modelScope() {
    const versions = new Set(), order = new Map();
    for (const target of detail.targets) {
      if (target.level === 'version') versions.add(target.id);
      else order.set(target.id, order.size);
    }
    const rank = row => order.get(row.target_id) ?? order.size;
    return {isModel: row => !versions.has(row.target_id), compare: (a, b) => rank(a) - rank(b)};
  }

  function firstIssueView({matches, records}) {
    if (!detail.result.issues.length) return '';
    const {isModel} = modelScope();
    const groups = new Map(detail.result.groups.map(group => [group.key, group]));
    const evidence = new Map([...records, ...(detail.baseline_records || []).filter(matches)]
      .map(record => [record.id, record]));
    for (const issue of detail.result.issues) {
      const group = issue.group_key && groups.get(issue.group_key);
      const id = issue.record_ids?.find(key => evidence.has(key));
      if (group ? !matches(group) : selectedBrand && !id) continue;
      const record = evidence.get(id);
      if ((group || record) && !isModel(group || record)) continue;
      const issueView = issueViewFor(issue);
      if (issueView) return issueView;
      const metric = record?.metric;
      if (legacyStockFields.includes(metric) && detail.formulas?.expected_closing) return 'supply';
      return Object.keys(resultViews).find(key => resultViews[key].metrics.includes(metric)) || 'change';
    }
    return '';
  }

  function filteredRecords(scope) {
    return scope.records.filter(record =>
      (!status || record.status === status) && (!sourceFilter || record.source_id === sourceFilter));
  }

  function recordsView(scope) {
    if (!detail?.records.length) return {content:emptyState('暂无待确认记录', action('view', '打开收件箱', {id:'sources'}))};
    const byId = new Map(detail.sources.map(source => [source.id, source]));
    const byTarget = new Map(detail.targets.map(target => [target.id, target.label]));
    const records = filteredRecords(scope);
    const rows = visiblePage(records).map(record => {
      const source = byId.get(record.source_id);
      const name = byTarget.get(record.target_id) || [record.model, record.variant].filter(Boolean).join(' / ');
      const check = '<td><input type="checkbox" data-rec-select="' + esc(record.id) +
        '" aria-label="' + esc('选择记录 ' + (name || record.source_ref || '')) + '"' +
        (selectedRecords.has(record.id) ? ' checked' : '') + (!canWrite() ? ' disabled' : '') + '></td>';
      const errors = record.confirmation_errors || [];
      return '<tr>' + check + cell(name || '未关联') + cell(detail.metrics[record.metric] || record.legacy_metric_label || '—') +
        '<td>' + esc(record.period || '未识别') + (record.location ? '<small>' + esc(record.location) + '</small>' : '') + '</td>' +
        numericCell(record.quantity) + '<td>' + statusBadge(record.status, errors.length) +
        (record.status === 'pending' && errors.length ? '<small class="rec-review-error" title="' +
          esc(errors.join('；')) + '">' + esc(errors[0]) + (errors.length > 1 ? ' 等 ' + errors.length + ' 项' : '') + '</small>' : '') + '</td>' +
        '<td>' + (source ? action('source', source.name, {id:source.id}) : '—') +
        '<small>' + esc(record.source_ref || '') + '</small></td>' +
        '<td>' + action('record', canWrite() ? '核对' : '查看', {id:record.id}) + '</td></tr>';
    });
    const filters = '<label class="field inline-field">状态<select data-rec-change="status">' +
      option('', '全部', status) + Object.entries(statusNames).map(([id, name]) => option(id, name, status)).join('') +
      '</select></label><label class="field inline-field">资料<select data-rec-change="source">' +
      option('', '全部', sourceFilter) + scope.sources.map(source => option(source.id, source.name, sourceFilter)).join('') +
      '</select></label>';
    const actions = '<div class="rec-row rec-filter"><span class="rec-count">' + records.length + ' 条</span><div class="rec-actions">' +
      '<span class="rec-count" data-rec-selected-count aria-live="polite">已选 ' + selectedRecords.size + '</span>' +
      action('select-page', rows.length && visiblePage(records).every(record => selectedRecords.has(record.id)) ? '取消本页' : '全选本页', {write:true, disabled:!records.length}) +
      action('clear-selection', '清空选择', {write:true, disabled:!selectedRecords.size}) +
      action('confirm-selected', '确认所选', {primary:true, write:true, disabled:!selectedRecords.size}) +
      action('exclude-selected', '排除所选', {write:true, disabled:!selectedRecords.size}) + '</div></div>';
    let body;
    if (status !== 'pending' || records.length) {
      body = table(['选择', '车型', '指标', '月份 / 库区', '数量', '核对状态', '原始资料', '操作'],
        rows, '没有符合条件的记录', {pinActions:true}) + pager(records.length);
    } else if (sourceFilter && scope.records.some(record => record.status === 'pending')) {
      body = emptyState('该资料没有待确认记录', action('view', '查看全部待确认', {id:'records'}));
    } else {
      const issueView = firstIssueView(scope);
      body = emptyState('暂无待确认记录', issueView
        ? action('show-issues', '查看异常结果', {id:issueView}) : action('view', '查看对账结果', {id:'results'}));
    }
    return {filters, content:actions + body};
  }

  function groupsTable(evidence, matchesResult, compare) {
    const formulas = detail.formulas || {};
    const changes = resultFilter === 'change', supply = resultFilter === 'supply';
    const showDifficulty = resultFilter === 'difficulty';
    const legacyStock = supply && formulas.expected_closing;
    const custom = key => key.startsWith('custom_');
    const extra = changes ? Object.keys(formulas).filter(custom) :
      resultFilter === 'forecast' ? forecastResults.filter(key => formulas[key]) : [];
    const scope = new Set(resultViews[resultFilter].metrics);
    if (changes) Object.keys(detail.metrics).filter(custom).forEach(key => scope.add(key));
    if (legacyStock) legacyStockFields.forEach(key => scope.add(key));
    if (supply) for (const term of formulas.supply_gap?.terms || []) scope.add(term.slice(1));
    const labels = detail.metrics;
    const metricKeys = [...scope].filter(key => key in labels);
    const hasMetric = (group, key) => group.record_ids?.[key]?.length || group.time_slices?.[key]?.slices?.length ||
      group.values?.[key] != null || group.baseline_values?.[key] != null;
    const byGroup = new Map(), unmatched = [], liveByGroup = new Map();
    const inProject = record => scope.has(record.metric);
    const groupByKey = new Map(detail.result.groups.map(group => [group.key, group]));
    const priority = issue => categoryOf(issue) === 'risk' ? 1 : 0;
    const issues = [...detail.result.issues].sort((a,b) => priority(b) - priority(a));
    for (const original of issues) {
      const group = groupByKey.get(original.group_key);
      // A missing month-end lock total blocks both results. Link the same issue without the SOP fields.
      const sharedLock = resultFilter === 'forecast' && original.view === 'difficulty' &&
        original.missing_metrics?.includes('locked_orders') && group?.plan_difficulty?.remaining_days === 0 &&
        forecastResults.some(k => group.forecast_basis?.[k]?.forecast != null);
      const issue = sharedLock ? missingForInputs(original, new Set(['locked_orders']), labels) : original;
      if (onlyIssues && issueCategory && categoryOf(issue) !== issueCategory) continue;
      const issueView = issueViewFor(issue);
      if (!sharedLock && issueView && resultFilter !== issueView) continue;
      const records = [...new Set(issue.record_ids || [])].flatMap(id => evidence.get(id) || []);
      const rawMetric = !issueView && records.length && records.every(r => r.metric === records[0].metric) && records[0].metric;
      // Imported totals cannot invalidate a plan-page value, a frozen forecast or a complete daily count.
      const daily = rawMetric === 'locked_orders' && group?.plan_difficulty?.locked != null &&
        ['月初至完整截至日累计', '完整日量汇总'].includes(group.plan_difficulty.lock_source);
      if (showDifficulty && (daily || (rawMetric === 'sop_plan' &&
          (detail.result.attainment_basis === 'latest_sop' || group?.opening)))) continue;
      const rawForecast = ['rep_forecast', 'demand_plan'].includes(rawMetric) &&
        (group?.opening || group?.forecast_basis || formulas.official_forecast_bias?.basis === 'pre_month_snapshot');
      if (issue.view === 'forecast_live' || (resultFilter === 'forecast' && group && (daily || rawForecast))) {
        if (onlyIssues) {
          if (!liveByGroup.has(issue.group_key)) liveByGroup.set(issue.group_key, []);
          liveByGroup.get(issue.group_key).push(issue);
        }
        continue;
      }
      if (issue.group_key && group) {
        if (!issueView && records.length && !records.some(inProject)) continue;
        if (!byGroup.has(issue.group_key)) byGroup.set(issue.group_key, []);
        byGroup.get(issue.group_key).push(issue);
      } else {
        const matches = records.filter(record => inPeriod(record) && matchesResult(record) && (!resultMonth || record.period?.slice(0, 7) === resultMonth) &&
          (!resultTarget || record.target_id === resultTarget) && (issueView || inProject(record)));
        if (!matches.length && (selectedBrand || resultMonth || resultTarget || records.length || (!issueView && !changes))) continue;
        const record = matches[0] || {};
        unmatched.push({group:{target_id:record.target_id, model:record.model || '未归组',
          period:record.period || '—', location:record.location || '—'}, issues:[issue], unmatched:true});
      }
    }
    const matchesScope = group => matchesResult(group) && (!resultMonth || group.period?.slice(0, 7) === resultMonth) &&
      (!resultTarget || group.target_id === resultTarget);
    const groups = detail.result.groups.filter(group => inPeriod(group) && matchesScope(group) &&
      (metricKeys.some(key => hasMetric(group, key)) ||
        byGroup.has(group.key) || (comparesLocks() && (group.plan_difficulty || metricKeys.some(k => group.opening?.values?.[k] != null))) ||
        extra.some(key => group.calculated?.[key] != null)));
    const entries = [...unmatched, ...groups.filter(group => !onlyIssues || byGroup.has(group.key))
      .map(group => ({group, issues:byGroup.get(group.key) || []}))];
    entries.sort((a, b) => compare(a.group, b.group));
    const byTarget = new Map((detail?.targets || []).map(target => [target.id, target.label]));
    const sourceNamesById = new Map(detail.sources.map(source => [source.id, source.name]));
    function gapNote(group) {
      if (resultFilter !== 'supply' || group.supply_gap != null) return '';
      const fields = (detail.formulas?.supply_gap?.terms || ['+sop_plan', '-supply_plan']).map(term => term.slice(1));
      if (!fields.some(key => hasMetric(group, key))) return '';
      if (fields.some(key => group.conflicts?.includes(key))) return '数值待核对';
      const missing = fields.filter(key => group.values?.[key] == null);
      if (missing.length) return '缺少同口径 ' + missing.map(key => labels[key]).join('、');
      if (fields.some(key => group.partial_baseline_metrics?.includes(key))) return '基准部分覆盖';
      return '合计范围不一致';
    }
    const showPlanChange = changes && formulas.plan_change?.basis === 'committee_plans';
    const committeeSource = group => showPlanChange && !group.location && Object.hasOwn(group, 'current_sop_plan');
    function sliceItems(group, key, comparison, latest) {
      const closing = key === 'month_end_supply_plan' && closingSupply(group);
      const series = group.time_slices?.[closing ? 'supply_plan' : key], slices = series?.slices || [];
      const selected = new Set(adoptedSlices(closing ? {...series, record_ids:closing.record_ids} : series));
      const plan = latest && group.plan_difficulty;
      return slices.filter(item => !plan || item.conflict || item.as_of !== plan.plan_as_of ||
        item.quantity !== plan.plan).map(item => {
        const lines = new Set();
        const records = item.observations || (item.record_ids || []).flatMap(id => evidence.get(id) || []);
        for (const record of records) {
          const source = sourceNamesById.get(record.source_id) || (record.source_id === 'baseline' ? 'SOP 基准' : '');
          const origin = [source, record.source_ref].filter(Boolean).join(' · ');
          if (origin) lines.add(origin + ' · ' + fmt(record.quantity));
        }
        const label = (item.as_of || '日期未注明') + ' · ' + fmt(item.quantity);
        const fromPlan = key === 'sop_plan' && committeeSource(group);
        const adopted = fromPlan && group.current_sop_record_id ? item.record_ids?.includes(group.current_sop_record_id) :
          selected.has(item) && (!fromPlan || (item.quantity != null && item.quantity === group.current_sop_plan));
        const mark = adopted && !comparison && !group.conflicts?.includes(key) ? '本次采用' : '';
        return '<li>' + esc(label) + (mark ? ' <span class="badge blue">' + mark + '</span>' : '') +
          (item.conflict ? ' <span class="badge warn">待核对</span>' : '') +
          [...lines].map(line => '<small>' + esc(line) + '</small>').join('') + '</li>';
      });
    }
    const openingNote = (group, key) => group.opening?.reason || group.opening?.missing?.[key] ||
      (group.opening?.snapshot_id ? '快照未记录' : '未留存快照信息');
    const forecastNote = (group, key) => {
      const basis = group.forecast_basis?.[key];
      if (group.opening) {
        if (group.period === comparisonMonth() && !isMonthly()) return '本月未结';
        if (basis?.forecast == null) return openingNote(group, key === 'official_forecast_bias' ? 'demand_plan' : 'rep_forecast');
        if (basis.locked_orders == null) return '月末锁单未确认';
        return '冻结预测 ' + fmt(basis.forecast) + ' 台 − 月结锁单 ' + fmt(basis.locked_orders) + ' 台';
      }
      return basis?.forecast != null && basis.week_of ? '预测基准 ' + basis.week_of + ' 周报' : '';
    };
    const expression = key => {
      const rule = formulas[key];
      if (!rule) return '';
      if (rule.basis === 'committee_plans') return '本次' + (labels.sop_plan || 'SOP计划量') + ' − 计委结论计划量';
      return rule.terms.map((term, index) => (index === 0 && term[0] === '+' ? '' : ' ' + (term[0] === '-' ? '−' : '+') + ' ') +
        (index === 0 ? forecastPrefix(rule) : '') + (labels[term.slice(1)] || term.slice(1))).join('');
    };
    const defs = [];
    const frozen = comparesLocks() && detail.result.groups.some(group => group.opening);
    const latestPlan = showDifficulty && detail.result.attainment_basis === 'latest_sop';
    const planLabel = latestPlan ? latestPlanLabel : frozen ? '上月末 24:00 冻结计划量' : 'SOP 计划量';
    for (const key of metricKeys) {
      if (latestPlan && key === 'sop_plan') {
        defs.push({key, label:labels[key], latest:true, basis:'取 SOP 计划页的最新值。历史月已按入库量修正时，取修正前最后一版计划',
          value:group => group.plan_difficulty?.plan,
          note:group => group.plan_difficulty?.plan_reason || ''});
        continue;
      }
      if (frozen && key !== 'locked_orders') {
        defs.push({key, label:labels[key], opening:true, basis:'各业务月开始前的自动快照，月内修订不替换冻结值',
          value:group => group.opening?.values?.[key],
          note:group => group.opening?.values?.[key] != null ? '' : openingNote(group, key)});
        continue;
      }
      if (resultFilter === 'forecast' && key !== 'locked_orders') {
        const formula = key === 'demand_plan' ? 'official_forecast_bias' : 'rep_forecast_bias';
        if (formulas[formula]?.basis === 'pre_month_weekly') {
          defs.push({key, label:labels[key], weekly:true, basis:'各业务月开始前最后一份周报',
            value:group => group.forecast_basis?.[formula]?.forecast,
            note:group => group.forecast_basis?.[formula]?.week_of ? '基准周报 ' + group.forecast_basis[formula].week_of : '未留存周报预测'});
          continue;
        }
      }
      if (frozen && key === 'locked_orders') {
        defs.push({key, label:labels[key], actual:true, basis:'当天锁单以次日或之后更新的订单为准。日表覆盖区间内跳过的日期按 0 台计。历史月取次月更新后的月表总量或完整日量合计',
          value:group => group.plan_difficulty?.locked,
          note:group => group.plan_difficulty?.locked != null ? lockDate(group.plan_difficulty) :
            group.conflicts?.includes(key) ? '锁单冲突' : group.unknown_lock_cutoff ?
              (isMonthly() || group.period < comparisonMonth() ? '月表未确认月结' : '缺少完整日量') :
            group.opening?.reason === '冻结量未分库区' ? '库区范围不一致' : '暂无完整锁单'});
        continue;
      }
      const planChange = key === 'sop_plan' && showPlanChange;
      defs.push({key, label:labels[key], value:group => planChange && committeeSource(group) ? group.current_sop_plan : group.values?.[key],
        basis:planChange ? '取数时 SOP 计划页的最新值' : '',
        badge:group => group.conflicts?.includes(key) ? '<span class="badge warn">冲突</span>' : '',
        note:group => group.partial_baseline_metrics?.includes(key) ? '基准部分覆盖' :
          group.values?.[key] == null && group.baseline_values?.[key] != null ? '基准 ' + fmt(group.baseline_values[key]) : ''});
      if (supply && key === 'supply_plan' && groups.some(closingSupply)) {
        defs.push({key:'month_end_supply_plan',label:'月末供应计划',
          basis:'供应兑现按业务月末 24:00 前最后一版有日期的供应计划核对',
          value:group => closingSupply(group)?.quantity,
          note:group => closingSupply(group) ? '计划资料日期 ' + closingSupply(group).dates.join('、') : ''});
      }
      if (planChange) {
        for (const [id, label] of planComparisons) {
          defs.push({key:'sop_plan', change:id, label:'较' + label, derived:true, formula:expression('plan_change'), signed:true,
            value:group => group.plan_change?.[id]?.delta});
        }
      }
    }
    if (showDifficulty) {
      defs.push({key:'plan_difficulty', label:difficultyLabel, derived:true,
        formula:difficultyFormula(planLabel),
        value:group => group.plan_difficulty});
      for (const metric of difficultyMetrics) {
        if (frozen && metric.key === 'locked') continue;
        defs.push({key:metric.key, label:metric.label, derived:true, progress:true, unit:metric.unit,
          value:group => difficultyValue(group.plan_difficulty, metric),
          note:group => metric.key === 'locked' && group.plan_difficulty ? lockDate(group.plan_difficulty) : ''});
      }
    }
    if (supply && formulas.supply_gap) defs.push({key:'supply_gap', label:formulas.supply_gap.label, derived:true,
      formula:expression('supply_gap') || 'SOP计划量 − 供应计划',
      value:group => group.supply_gap, tone:group => group.supply_gap > 0 ? ' rec-shortfall' : '', note:gapNote});
    if (legacyStock) defs.push({key:'expected_closing', label:legacyStock.label, derived:true, formula:expression('expected_closing'),
      value:group => group.balance?.expected_closing},
      {key:'stock_difference', label:'库存差额', derived:true, formula:'实际期末库存 − ' + legacyStock.label,
        value:group => group.balance?.difference});
    for (const key of extra) defs.push({key, label:formulas[key].label, derived:true, formula:expression(key),
      value:group => group.calculated?.[key], note:group => forecastResults.includes(key) ? forecastNote(group, key) : ''});

    const matched = entries.filter(entry => !entry.unmatched);
    const orphans = entries.filter(entry => entry.unmatched);
    cellEntries = matched;
    cellContext = {defs:new Map(defs.filter(def => !def.change).map(def => [def.key, def])), sliceItems, showPlanChange,
      formulas, byTarget, evidence, labels};
    const chips = issues => issues.map(issue => action('issue', issue.title,
      {id:issue.id, title:issue.detail, cls:'rec-chip ' + severity(issue)})).join('');
    // Live warnings can include future months. Keep them outside the frozen comparison columns.
    const liveGroups = liveByGroup.size ? detail.result.groups.filter(g => liveByGroup.has(g.key) && matchesScope(g)).sort(compare) : [];
    const liveList = liveGroups.length ? '<details class="rec-basis"' + (entries.length ? '' : ' open') +
      '><summary><span class="rec-basis-label">取数时预测异常</span><span>' +
      liveGroups.reduce((n, g) => n + liveByGroup.get(g.key).length, 0) + ' 项</span></summary><dl>' +
      liveGroups.map(g => '<dt>' + esc([byTarget.get(g.target_id) || g.model, g.period, g.location].filter(Boolean).join(' · ')) +
        '</dt><dd>' + chips(liveByGroup.get(g.key)) + '</dd>').join('') + '</dl></details>' : '';
    if (!matched.length && !orphans.length) {
      return {meta:'', basisDetail:'', body: liveList || emptyState(onlyIssues ? '当前筛选下暂无异常' : '当前筛选下暂无对账数据', '',
        onlyIssues ? '取消「仅看异常」可查看全部对账数据。' : '调整月份、车型或对账项目，或先导入并确认资料。')};
    }
    const periods = [...new Set(matched.map(entry => entry.group.period))].sort();
    if (comparesLocks()) {
      if (!resultMonth && !onlyIssues && selectedReport === 'workspace' && !periods.includes(comparisonMonth())) {
        periods.push(comparisonMonth());
      }
      periods.reverse();
    }
    const blocks = [], blockByKey = new Map();
    matched.forEach((entry, index) => {
      const {group} = entry;
      const base = (group.target_id || group.model || '') + '\u001f' + (group.location || '');
      let key = base;
      for (let copy = 1; blockByKey.get(key)?.cells.has(group.period); copy++) key = base + '#' + copy;
      if (!blockByKey.has(key)) {
        const block = {label:byTarget.get(group.target_id) || group.model || '未关联车型', location:group.location || '', cells:new Map()};
        blockByKey.set(key, block);
        blocks.push(block);
      }
      blockByKey.get(key).cells.set(group.period, index);
    });
    const filled = (def, group) => def.value(group) != null || !!def.badge?.(group) || !!def.note?.(group) ||
      byGroup.get(group.key)?.some(issue => issue.missing_metrics?.includes(def.key));
    const visibleBlocks = visiblePage(blocks);
    const columnNotes = new Map();
    if (comparesLocks()) {
      const lock = defs.find(def => def.actual || def.key === 'locked');
      const opening = defs.filter(def => def.opening || def.latest);
      const forecasts = defs.filter(def => forecastResults.includes(def.key));
      for (const period of periods) {
        const column = visibleBlocks.map(block => matched[block.cells.get(period)]?.group).filter(Boolean);
        if (!column.length) continue;
        const notes = new Set();
        // Only move a note into the heading when it applies across the visible column.
        function share(lines) {
          const note = lines[0]?.note(column[0]);
          if (note && column.every(group => lines.every(line => line.note(group) === note))) notes.add(note);
        }
        if (lock && (frozen || column.length > 1)) share([lock]);
        const lag = column[0].plan_difficulty?.lag_days;
        const sharedLag = showDifficulty && notes.size > 0 && lag > 0 &&
          column.every(group => group.plan_difficulty?.lag_days === lag);
        if (sharedLag) notes.add('滞后 ' + lag + ' 天');
        if (frozen) {
          share(opening);
          if (column.every(group => forecasts.every(line => line.value(group) == null))) share(forecasts);
        }
        const headings = [...notes].filter(note => !column.every(group =>
          byGroup.get(group.key)?.some(issue => issue.title === note)));
        columnNotes.set(period, {notes, headings, sharedLag});
      }
    }
    function valueCell(def, index, blockLabel, period) {
      if (index === undefined) return '<td class="rec-void"></td>';
      const group = matched[index].group, value = def.value(group);
      const {notes, sharedLag} = columnNotes.get(period) || {};
      if (def.key === 'plan_difficulty') {
        if (!value) {
          const missing = selectedReport !== 'workspace' && group.period <= (detail.created_at || '').slice(0,7);
          return '<td class="rec-number rec-difficulty-empty">' + (missing ? '未留存' : '—') + '</td>';
        }
        const basis = !group.opening && value.plan != null && value.plan !== group.values?.sop_plan ? 'SOP 计划量 ' + fmt(value.plan) + ' 台 · ' : '';
        const summary = basis + difficultySummary(value, {showLag:!sharedLag});
        return '<td class="rec-number"><button type="button" class="rec-cell rec-difficulty" data-rec="cell" data-id="' +
          index + ':plan_difficulty" aria-label="' + esc([blockLabel, period, difficultyLabel, summary].join(' ')) + '">' +
          (notes?.has(summary) ? '—' : esc(summary)) + '</button></td>';
      }
      const badge = def.badge?.(group) || '', note = def.note?.(group) || '';
      const inlineNote = note && !notes?.has(note) && !byGroup.get(group.key)?.some(issue => issue.title === note);
      if (def.progress) {
        if (value == null && !note) return '<td class="rec-number rec-difficulty-empty">—</td>';
        const unit = value != null ? def.unit : '';
        const label = [blockLabel, period, def.label, note, value ?? '—', unit].filter(Boolean).join(' ');
        return '<td class="rec-number"><button type="button" class="rec-cell rec-progress-value" data-rec="cell" data-id="' +
          index + ':' + def.key + '" aria-label="' + esc(label) + '">' +
          (inlineNote ? '<small class="rec-lock-date">' + esc(note) + '</small> ' : '') + esc(value ?? '—') +
          (unit ? ' <small>' + unit + '</small>' : '') + '</button></td>';
      }
      const explicit = def.latest || def.opening || def.actual || (frozen && forecastResults.includes(def.key));
      const text = explicit && value == null && inlineNote ? note : def.signed && value > 0 ? '+' + fmt(value) : fmt(value);
      const tone = def.signed ? (value > 0 ? ' rec-delta-up' : value < 0 ? ' rec-delta-down' : value === 0 ? ' rec-delta-flat' : '') :
        def.tone?.(group) || '';
      const meeting = def.change && group.plan_change?.[def.change]?.meeting_date;
      const timing = def.weekly || def.key === 'month_end_supply_plan' ? '' :
        def.actual ? lockFileTime(group.plan_difficulty) : def.latest && value != null ? planVersion(group.plan_difficulty) :
        meeting ? '计委决议日 ' + meeting : !explicit && !def.derived && value != null
        ? (def.key === 'inbound_actual' ? '' : '资料日期 ') + versionDate(group, def.key, committeeSource(group)) : '';
      const hint = [timing, note].filter(Boolean).join(' · ');
      const label = [blockLabel, period, def.label, badge ? '冲突' : text, timing, text !== note && note].filter(Boolean).join(' ');
      return '<td class="rec-number' + tone + (value == null && !badge ? ' rec-blank' : '') + '"><button type="button" class="rec-cell' +
        (note && !explicit ? ' has-note' : '') + '" data-rec="cell" data-id="' + index + ':' + esc(def.key) + '" aria-label="' + esc(label) + '"' +
        (hint ? ' title="' + esc(hint) + '"' : '') + '>' +
        (def.actual && inlineNote && value != null ? '<small class="rec-lock-date">' + esc(note) + '</small> ' : '') + (badge || esc(text)) + '</button></td>';
    }
    const visibleMetrics = new Set();
    const body = visibleBlocks.map(block => {
      const indexes = periods.map(period => block.cells.get(period));
      const hasIssues = indexes.some(index => index !== undefined && matched[index].issues.length);
      const hasProgress = showDifficulty && indexes.some(index => index !== undefined && matched[index].group.plan_difficulty);
      let rows = defs.filter(def => (!def.progress || hasProgress) &&
        (def.formula || showEmpty || indexes.some(index => index !== undefined && filled(def, matched[index].group))));
      if (!rows.length) rows = defs.slice(0, 1);
      for (const row of rows) visibleMetrics.add(row);
      const lines = [...(hasIssues ? [{issue:true, label:'异常'}] : []), ...rows];
      const location = block.location && block.location !== '全部仓库' ? '<small>' + esc(block.location) + '</small>' : '';
      return '<tbody class="rec-block' + (hasIssues ? ' has-issues' : '') + '">' + lines.map((line, row) => '<tr' +
        (line.issue ? ' class="rec-issue-row"' : line.derived ? ' class="rec-derived"' : '') + '>' +
        (row ? '' : '<th scope="rowgroup" rowspan="' + lines.length + '" class="rec-col-model">' + esc(block.label) + location + '</th>') +
        '<th scope="row" class="rec-col-metric"' + (line.formula ? ' title="' + esc(line.key === 'plan_difficulty' ? line.formula : line.label + ' = ' + line.formula) + '"' : '') + '>' +
        esc(line.label) + '</th>' +
        indexes.map((index, column) => line.issue
          ? '<td class="rec-issue-cell">' + (index === undefined ? '' : chips(matched[index].issues)) + '</td>'
          : valueCell(line, index, block.label, periods[column])).join('') + '</tr>').join('') + '</tbody>';
    }).join('');
    const orphanList = orphans.length ? '<div class="rec-orphans"><strong>未归入车型月份的异常</strong>' +
      orphans.map(({group, issues}) => '<div class="rec-orphan">' + chips(issues) + '<span>' +
        esc([byTarget.get(group.target_id) || group.model, group.period, group.location].filter(value => value && value !== '—').join(' · ')) +
        '</span></div>').join('') + '</div>' : '';
    const basis = new Map();
    const restored = !frozen && matched.some(({group}) => group.restored_plan);
    const hasVersions = selectedReport === 'workspace' || matched.some(({group}) => group.time_slices);
    let formula = '';
    for (const line of visibleMetrics) {
      if (line.change) formula = '计划量改动 = 车型 SOP 合计 − 计委结论量（按取数月回看）';
      else if (forecastResults.includes(line.key)) formula = '销量预测偏差 = ' + (frozen ? '上月末 24:00 冻结预测' : '月前周报预测') + ' − 月结锁单量';
      else if (line.key === 'supply_gap') formula = line.label + ' = ' + line.formula;
      else if (line.key === 'attainment' || line.key === 'plan_difficulty') {
        formula = '达成率 = 截至完整日累计锁单 ÷ ' + planLabel;
        if (line.key === 'plan_difficulty') basis.set(basisLabels.plan_difficulty, [line.label]);
      } else {
        const source = !hasVersions && basisLabels[line.key] === latestVersion ? '批次留存值，未留存版本日期' : basisLabels[line.key];
        const text = restored && line.key === 'sop_plan' ? '入库修正月取上月末 24:00 冻结值，其余取' +
          (showPlanChange ? ' SOP 计划页截至取数时的最新值' : '截至取数日最新确认版') :
          line.basis || source || line.formula || '截至取数时已确认的当月资料';
        if (!basis.has(text)) basis.set(text, []);
        basis.get(text).push(line.label);
      }
    }
    if (showPlanChange) {
      const slots = matched.find(({group}) => group.plan_change)?.group.plan_change;
      const [older, previous, current] = planComparisons.map(([id]) => slots?.[id]?.month);
      const prior = older && previous ? older + '、' + previous : '取数月前两个月';
      basis.set(prior + ' 各取最后一次适用的一级计委，' + (current || '取数月') + ' 取当时最近一次适用的计委（不限级别）', ['计委结论']);
    }
    if (supply && formula && !legacyStock && hasVersions && !restored) formula += '（截至取数日的最新确认版）';
    const meta = blocks.length ? '<div class="rec-result-meta">' +
      '<button type="button" class="rec-basis-toggle" data-rec="toggle-basis" aria-expanded="' + basisOpen +
      '" aria-controls="rec-basis-detail" title="' + esc(formula) + '">' +
      '<span class="rec-basis-label">取数口径</span>' +
      (formula ? '<span class="rec-basis-formula">' + esc(formula) + '</span>' : '') +
      '</button><span class="rec-capture">' + esc(captureTime()) + '</span></div>' : '';
    const basisDetail = blocks.length ? '<div class="rec-basis-detail" id="rec-basis-detail"' + (basisOpen ? '' : ' hidden') + '><dl>' +
      [...basis].map(([text, names]) => '<dt>' + esc(names.join('、')) + '</dt><dd>' + esc(text) + '</dd>').join('') +
      '</dl></div>' : '';
    const cutoffs = new Map(groups.filter(g => frozen && !latestPlan && g.opening?.cutoff).map(g => [g.period,
      (g.opening.reason === '缺少月初快照' ? '应冻结' : showDifficulty ? '计划冻结' : '预测冻结') + ' ' + g.opening.cutoff]));
    const head = '<thead><tr><th scope="col" class="rec-col-model">车型</th><th scope="col" class="rec-col-metric">指标</th>' +
      periods.map(period => '<th scope="col" class="rec-col-period' + (period.slice(0, 7) === currentMonth ? ' is-current' : '') + '">' +
        esc(period) + (cutoffs.has(period) ? '<small>' + esc(cutoffs.get(period)) + '</small>' :
          !frozen && detail.period_cutoffs?.[period] ? '<small>业务月末 ' + esc(detail.period_cutoffs[period]) + '</small>' : '') +
        (columnNotes.get(period)?.headings || []).map(note => '<small>' + esc(note.startsWith('完整至 ') ? '锁单' + note : note) + '</small>').join('') +
        '</th>').join('') +
      '</tr></thead>';
    const bodyHtml = liveList + (blocks.length ? '<div class="table-scroll rec-matrix-scroll" tabindex="0"><table class="rec-matrix">' + head + body +
      '</table></div>' + pager(blocks.length) : '') + orphanList;
    return {meta, basisDetail, body: bodyHtml};
  }

  function coveredMonths(issueRecords, isModel = modelScope().isModel) {
    if (comparesLocks()) {
      const months = new Set([...detail.result.groups, ...issueRecords].filter(r => isModel(r) && inPeriod(r)).map(r => r.period));
      if (selectedReport === 'workspace') months.add(comparisonMonth());
      return [...months].sort().reverse();
    }
    const extra = new Set(detail.result.groups.filter(g => g.comparison_only).map(g => g.period));
    return [...new Set([...(detail.months || detail.result.groups.map(group => group.period)), ...issueRecords.map(record => record.period)]
      .map(period => period?.slice(0, 7)).filter(month => /^\d{4}-\d{2}$/.test(month) && !extra.has(month)))].sort();
  }

  function resultsView({matches}) {
    if (!detail) return {content:emptyState('暂无对账数据')};
    const issueIds = new Set(detail.result.issues.flatMap(issue => issue.record_ids || []));
    const records = [...detail.records, ...(detail.baseline_records || [])];
    const issueRecords = records.filter(record => issueIds.has(record.id));
    const evidence = new Map();
    for (const record of records) {
      if (!evidence.has(record.id)) evidence.set(record.id, []);
      evidence.get(record.id).push(record);
    }
    const {isModel, compare} = modelScope();
    const months = coveredMonths(issueRecords, isModel);
    if (resultMonth && !months.includes(resultMonth)) resultMonth = '';
    const matchesResult = row => isModel(row) && matches(row);
    const targetIds = new Set([...detail.result.groups, ...issueRecords].filter(row => matchesResult(row) && inPeriod(row)).map(row => row.target_id));
    if (resultTarget && !targetIds.has(resultTarget)) resultTarget = '';
    const targets = (detail?.targets || []).filter(target => targetIds.has(target.id));
    const toggles = '<div class="segmented rec-segmented" role="group" aria-label="对账项目">' +
      Object.entries(resultViews).map(([key, item]) => '<button type="button" data-rec="result-filter" data-id="' + key +
        '" aria-pressed="' + (resultFilter === key) + '">' + item.label + '</button>').join('') + '</div>';
    const picker = '<label class="field inline-field">车型<select data-rec-change="result-target">' +
      option('', '全部车型', resultTarget) +
      targets.map(target => option(target.id, target.label, resultTarget)).join('') +
      '</select></label>';
    const monthPicker = '<label class="field inline-field">覆盖月份<select data-rec-change="result-month">' +
      option('', '全部月份', resultMonth) + months.map(month => option(month, month, resultMonth)).join('') +
      '</select></label>';
    const check = (key, checked, label) => '<label class="rec-check"><input type="checkbox" data-rec-change="' + key + '"' +
      (checked ? ' checked' : '') + '>' + label + '</label>';
    const categories = onlyIssues ? '<select class="control" data-rec-change="issue-category" aria-label="异常类别">' +
      option('', '全部异常', issueCategory) + Object.entries(issueCategories).map(([key,label]) =>
        option(key, label, issueCategory)).join('') + '</select>' : '';
    const table = groupsTable(evidence, matchesResult, compare);
    const options = '<div class="rec-row rec-filter rec-result-options">' + toggles +
      '<div class="rec-filter-checks">' + check('only-issues', onlyIssues, '仅看异常') + categories +
      check('show-empty', showEmpty, '显示空指标') + '</div>' + table.meta + '</div>' + table.basisDetail;
    return {filters:monthPicker + picker, content:options + table.body};
  }

  function workflow(activeView, {records, sources}) {
    const pending = records.filter(record => record.status === 'pending').length;
    const steps = [
      ['sources', '资料', sources.length, false],
      ['records', '待确认', pending, true],
      ['results', '对账结果', 0, false],
    ];
    return '<div class="rec-steps" role="tablist" aria-label="资料对账流程">' + steps.map(([key, label, count, attention], index) => {
      const isCurrent = key === activeView;
      return '<button type="button" class="rec-step" data-rec="view" data-id="' + key +
        '" role="tab" id="rec-tab-' + key + '" aria-controls="rec-panel" aria-selected="' + isCurrent +
        '" tabindex="' + (isCurrent ? '0' : '-1') + '"><span class="rec-step-index" aria-hidden="true">' + (index + 1) +
        '</span><span>' + label + '</span>' + (count ? '<span class="rec-step-count' + (attention ? ' attention' : '') + '">' +
        count + '</span>' : '') + '</button>';
    }).join('') + '</div>';
  }

  function reportKind() {
    if (selectedReport === 'workspace') return ['blue', '实时资料'];
    if (isMonthly()) return detail?.status === 'final' ? ['good', '已定稿'] : ['warn', '待补数'];
    if (selectedReport.startsWith('weekly/')) return ['neutral', '周报存档'];
    if (selectedReport.startsWith('manual/')) return ['neutral', '手动存档'];
    return ['neutral', '历史记录'];
  }

  function batchMeta() {
    if (!detail) return '';
    const parts = [];
    if (isMonthly()) parts.push(detail.status === 'final'
      ? ['定稿于 ' + date(detail.finalized_at), detail.finalized_by].filter(Boolean).join(' · ') : '生成于 ' + date(detail.created_at));
    const months = coveredMonths([]).sort();
    if (months.length) parts.push('覆盖 ' + months[0] + (months.length > 1 ? ' 至 ' + months.at(-1) : ''));
    return parts.map(part => '<span>' + esc(part) + '</span>').join('');
  }

  function manualReportOptions() {
    const names = new Set(), repeatedNames = new Set(), saves = new Map();
    for (const {name} of manual) {
      if (names.has(name)) repeatedNames.add(name);
      names.add(name);
    }
    // Number same-second saves in creation order while keeping the newest option first.
    return [...manual].reverse().map(item => {
      let label = item.name;
      if (repeatedNames.has(label)) {
        label += ' · ' + date(item.created_at);
        const occurrence = (saves.get(label) || 0) + 1;
        saves.set(label, occurrence);
        if (occurrence > 1) label += '（' + occurrence + '）';
      }
      return option('manual/' + item.id, label, selectedReport);
    }).reverse().join('');
  }

  function showPanel(toolbar, head, panel) {
    if (tools) tools.innerHTML = toolbar;
    host.innerHTML = '<h1 class="visually-hidden">资料对账</h1>' + (tools ? '' : toolbar) + '<section class="card rec-card"><div class="rec-head">' +
      '<strong class="rec-batch-title">批次对账</strong>' + head + '</div>' + panel + '</section>';
  }

  function render() {
    if (!isActive()) return;
    const weeklyOptions = weekly.map(item => option('weekly/' + item.week_of, item.week_of + ' 周报', selectedReport)).join('');
    const monthlyOptions = monthly.map(item => option('monthly/' + item.month,
      item.month + ' 月末 · ' + (item.status === 'final' ? '已定稿' : '待补数'), selectedReport)).join('');
    const manualOptions = manualReportOptions();
    const history = rounds.map(item => option(item.id, item.name, selectedReport)).join('');
    const picker = '<label class="field inline-field">对账批次<select data-rec-change="report">' +
      option('workspace', '当前资料', selectedReport) + (monthlyOptions ? '<optgroup label="月末对账">' + monthlyOptions + '</optgroup>' : '') +
      (manualOptions ? '<optgroup label="手动对账">' + manualOptions + '</optgroup>' : '') +
      (weeklyOptions ? '<optgroup label="周度对账">' + weeklyOptions + '</optgroup>' : '') +
      (history ? '<optgroup label="历史记录">' + history + '</optgroup>' : '') + '</select></label>';
    const [tone, kind] = reportKind();
    const monthActions = isMonthly() && detail && detail.status !== 'final'
      ? action('supplement', '去补数', {disabled:!serviceWritable()}) + action('retry', '刷新草案') +
        action('finalize', '定稿', {primary:true, disabled:!canFinalize()}) : '';
    const scope = brandScope();
    const head = workflow(view, scope) +
      '<div class="rec-head-meta"><span class="badge ' + tone + '">' + kind + '</span>' + batchMeta() + '</div>' +
      '<div class="rec-actions">' + monthActions + action('import', '资料导入', {primary:!monthActions, disabled:!serviceWritable()}) +
      action('metrics', '指标维护', {write:true}) + action('export', '导出 Excel', {disabled:!detail}) +
      action('summary', '例会摘要', {disabled:!detail}) +
      action('save-batch', '保存当前对账批次', {disabled:!serviceWritable()}) + '</div>';
    const panels = {sources:inbox, records:recordsView, results:resultsView};
    const {filters = '', content} = panels[view](scope);
    const toolbar = '<div class="rec-row rec-tools" role="group" aria-label="资料对账筛选">' +
      picker + scope.picker + filters + '</div>';
    showPanel(toolbar, head,
      '<div class="rec-panel" role="tabpanel" id="rec-panel" tabindex="0" aria-labelledby="rec-tab-' + view + '">' +
      content + '</div>');
  }

  function resetResults() {
    view = 'results';
    resultFilter = 'change';
    resultMonth = '';
    resultTarget = '';
    onlyIssues = false;
    basisOpen = false;
    issueCategory = '';
    clearSelection();
  }

  async function load({showResults = false} = {}) {
    if (showResults) resetResults();
    const ticket = ++request;
    detail = null;
    progressDay = beijingDay();
    if (isActive()) {
      showPanel('', '', '<div class="loading-state" role="status"><span class="loading-spinner" aria-hidden="true"></span><strong>正在读取对账</strong></div>');
    }
    try {
      const index = await api(ROOT);
      if (ticket !== request || !isActive()) return;
      rounds = index.rounds || [];
      weekly = index.weekly_results || [];
      monthly = index.monthly_results || [];
      manual = index.manual_results || [];
      currentMonth = index.current_month;
      currentDate = index.current_date;
      const next = await api(roundPath());
      if (ticket !== request || !isActive()) return;
      clearSelection();
      detail = next;
      nextDraftCheck = Date.now() + 60_000;
      render();
    } catch (error) {
      if (ticket !== request || !isActive()) return;
      showPanel('', '', '<div class="empty-state" role="alert"><strong>' + esc(error.message) +
        '</strong> ' + action('retry', '重新读取') + '</div>');
    }
  }

  async function pollDraft(canUpdate = () => true) {
    if (isActive() && selectedReport === 'workspace' && progressDay !== beijingDay() && canUpdate()) return load();
    if (!isActive() || !isMonthly() || detail?.status !== 'pending' || checkingDraft || Date.now() < nextDraftCheck) return;
    const ticket = request;
    checkingDraft = true;
    nextDraftCheck = Date.now() + 60_000;
    try {
      const next = await api(roundPath());
      if (ticket !== request || !isActive() || !canUpdate() ||
          (next.status === detail.status && next.review_token === detail.review_token)) return;
      clearSelection();
      detail = next;
      const entry = monthly.find(item => item.month === next.month_of);
      if (entry) entry.status = next.status;
      const scroll = host.querySelector('.table-scroll')?.scrollLeft || 0;
      render();
      const table = host.querySelector('.table-scroll');
      if (table) table.scrollLeft = scroll;
    } finally {
      checkingDraft = false;
    }
  }

  function ownerInput() {
    if (isOwnerLocked()) return '<input type="hidden" name="owner" value="' + esc(getOwner()) + '">';
    return '<label class="field">操作人<input id="rec-owner" name="owner" maxlength="100" required value="' +
      esc(getOwner()) + '"></label>';
  }

  function formDialog(title, fields, submitLabel, save, {editable=true, afterSave, afterError, onBack, confirmPending=false}={}) {
    openDialog('<h2>' + esc(title) + '</h2><form id="rec-form"><div class="rec-dialog-grid">' + fields +
      '</div><p class="field-error" role="alert"></p><div class="dialog-actions">' +
      '<button type="button" data-close class="button">' + (editable ? '取消' : '关闭') + '</button>' +
      (onBack ? '<button type="button" class="button" data-rec-back>返回关联记录</button>' : '') +
      (confirmPending ? '<button type="submit" class="button secondary">保存修改</button>' : '') +
      (editable ? '<button type="submit" class="button primary"' + (confirmPending ? ' data-confirm' : '') + '>' +
        esc(confirmPending ? '确认记录' : submitLabel) + '</button>' : '') +
      '</div></form>');
    const form = document.getElementById('rec-form');
    form.querySelector('[data-rec-back]')?.addEventListener('click', () => { closeDialog(); onBack(); });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (!editable) return;
      const submits = [...form.querySelectorAll('button[type="submit"]')];
      if (submits.some(button => button.disabled)) return;
      const errorField = form.querySelector('.field-error');
      const values = Object.fromEntries(new FormData(form));
      if (event.submitter?.hasAttribute('data-confirm')) values.status = 'confirmed';
      submits.forEach(button => { button.disabled = true; });
      errorField.textContent = '';
      try {
        await save(values);
        rememberOwner(values.owner?.trim());
      } catch (error) {
        if (afterError) {
          closeDialog();
          await afterError(error);
          return;
        }
        errorField.textContent = error.message;
        submits.forEach(button => { button.disabled = false; });
        return;
      }
      const dialog = form.closest('dialog');
      const closed = afterSave && dialog?.open
        ? new Promise(resolve => dialog.addEventListener('close', resolve, {once:true})) : null;
      closeDialog();
      try {
        if (closed) await closed;
        await afterSave?.();
      }
      catch (error) { toast(error.message, true); }
    });
  }

  function saveBatch() {
    if (!serviceWritable()) return;
    const requestId = crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, '0')).join('');
    const fields = '<label class="field rec-full">批次名称<input name="name" maxlength="120" required value="' +
      esc(currentDate + ' 资料对账') + '"></label><div class="field">资料来源<strong>当前资料</strong></div>' + ownerInput();
    let created;
    formDialog('保存当前对账批次', fields, '保存批次', async ({name, owner}) => {
      if (!serviceWritable()) throw new Error('服务处于维护状态，暂时无法保存批次。');
      if (!name.trim()) throw new Error('请填写批次名称。');
      created = await api(ROOT + '/manual', {name:name.trim(), owner, request_id:requestId});
      await syncRevisions();
    }, {afterSave:() => selectReport('manual/' + created.id)});
  }

  function finalizeMonth() {
    if (!canFinalize()) return;
    const report = selectedReport;
    const {month_of, revision, review_token} = detail;
    const url = roundPath() + '/finalize';
    const pending = detail.result.stats?.pending_records ?? detail.records.filter(record => record.status === 'pending').length;
    const issues = detail.result.issues.length;
    const outstanding = [pending && (pending + ' 条待确认记录'), issues && (issues + ' 项异常')].filter(Boolean);
    const fields = '<p class="rec-full">定稿后将锁定 ' + esc(month_of) +
      ' 的对账结果，后续补录不会改变本次定稿。此操作不可撤销。</p>' +
      (outstanding.length ? '<p class="rec-full rec-warnings">当前仍有' + esc(outstanding.join('、')) + '。</p>' : '') + ownerInput();
    formDialog('确认月末对账定稿', fields, '确认定稿', async ({owner}) => {
      if (selectedReport !== report || !canFinalize()) throw new Error('当前月报无法定稿。');
      await api(url, {owner, revision, review_token});
      await syncRevisions();
    }, {
      async afterSave() {
        if (selectedReport === report) await load();
        toast(month_of + ' 月末对账已定稿');
      },
      async afterError(error) {
        if (selectedReport === report) await load();
        toast(error.status === 409 ? '月报已变更，请复核最新结果后再定稿。' : error.message, true);
      },
    });
  }

  function editMetrics() {
    if (!canWrite()) return;
    const {metrics: labels, formulas, revision} = detail;
    const percent = detail.alert_thresholds?.min_percent ?? 10;
    const url = roundPath() + '/metrics';
    const newKey = () => 'custom_' + Array.from(crypto.getRandomValues(new Uint32Array(3)), n => n.toString(36)).join('');
    function row(key, label, expression, fixed = false) {
      const formula = expression !== undefined;
      return '<div class="rec-rule-row" data-rule="' + esc(key) + '"><label class="field">' +
        (formula ? '计算指标' : '基础指标') + '<input data-label required maxlength="40" value="' + esc(label) + '"' + (fixed ? ' readonly' : '') + '></label>' +
        (Array.isArray(expression) ? '<label class="field">固定公式<textarea data-expr readonly rows="3">' +
          esc(expression.join('\n')) + '</textarea></label>' :
          formula ? '<label class="field">' + (fixed ? '固定公式' : '公式') + '<input data-expr required placeholder="指标名称 + 指标名称" value="' +
          esc(expression) + '"' + (fixed ? ' readonly' : '') + '></label>' : '') +
        (key.startsWith('custom_') ? '<button type="button" class="button small" data-remove>移除</button>' : '') + '</div>';
    }
    const difficultyRule = row('plan_difficulty', difficultyLabel,
      [difficultyFormula(latestPlanLabel), '所需提速 = 剩余日均所需 ÷ 近7天日均（不足时取近28天）− 1'], true);
    const originalExpressions = new Map();
    const formulaRows = difficultyRule + Object.entries(formulas).map(([key, rule]) => {
      if (rule.basis === 'committee_plans') {
        return row(key, rule.label, planComparisons.map(([,label]) => '本次' + labels.sop_plan + ' − ' + label + '结论计划量'), true);
      }
      const fixed = !!forecastPrefix(rule);
      const expression = rule.terms.map((term, i) => (i === 0 && term[0] === '+' ? '' : term[0] + ' ') +
        (i === 0 ? forecastPrefix(rule) : '') + labels[term.slice(1)]).join(' ');
      originalExpressions.set(key, expression);
      return row(key, rule.label, expression, fixed);
    }).join('');
    const group = (id, title, rows) => '<fieldset class="rec-rule-group"><legend>' + title +
      (id === 'rec-base' ? ' · 月末 24:00' : '（<span data-formula-count>' + (Object.keys(formulas).length + 1) + '</span>）') + '</legend><div id="' +
      id + '">' + rows + '</div><button type="button" class="button" data-add="' + id + '">新增' + title + '</button></fieldset>';
    const alertSettings = '<fieldset class="rec-rule-group"><legend>业务预警阈值</legend><div class="rec-threshold-fields">' +
      '<label class="field">最小偏差率（%）<input type="number" name="min_percent" min="1" max="100" step="1" required value="' +
      esc(percent) + '"></label><p>按偏差率绝对值判断。零基准有差异时单独提醒。供应缺口大于 0 台即提醒。</p></div></fieldset>';
    const fields = group('rec-formulas', '计算指标', formulaRows) + alertSettings +
      group('rec-base', '基础指标', Object.entries(labels).map(([key, label]) => row(key, label)).join('')) +
      ownerInput();
    formDialog('指标维护', fields, '保存', async values => {
      const metrics = {}, nextFormulas = {}, nextThresholds = {min_percent:Number(values.min_percent)};
      if (!Number.isSafeInteger(nextThresholds.min_percent) || nextThresholds.min_percent < 1) throw new Error('偏差率须为正整数。');
      if (nextThresholds.min_percent > 100) throw new Error('最小偏差率须在 1% 至 100% 之间。');
      for (const item of form.querySelectorAll('#rec-base [data-rule]')) {
        metrics[item.dataset.rule] = item.querySelector('[data-label]').value.trim();
      }
      const names = new Map(Object.entries(metrics).map(([key, name]) => [name, key]));
      // Keep formula references intact when a base metric is renamed in this edit.
      for (const [key, previous] of Object.entries(labels)) {
        if (key in metrics && !names.has(previous)) names.set(previous, key);
      }
      for (const item of form.querySelectorAll('#rec-formulas [data-rule]')) {
        const key = item.dataset.rule;
        if (key === 'plan_difficulty') continue;
        if (forecastPrefix(formulas[key]) || formulas[key]?.basis === 'committee_plans') {
          nextFormulas[key] = formulas[key];
          continue;
        }
        const label = item.querySelector('[data-label]').value.trim();
        let expression = item.querySelector('[data-expr]').value.trim();
        // Unedited expressions keep their original IDs even when a different
        // metric takes over an old label in the same submission.
        if (expression === originalExpressions.get(key)) {
          if (formulas[key].terms.some(term => !Object.hasOwn(metrics, term.slice(1)))) {
            throw new Error(label + '引用的基础指标已移除，请更新公式。');
          }
          nextFormulas[key] = {...formulas[key], label};
          continue;
        }
        expression = expression.replaceAll('＋', '+').replace(/[－−]/g, '-');
        if (!/^[+-]/.test(expression)) expression = '+' + expression;
        const parts = [...expression.matchAll(/([+-])([^+-]+)/g)];
        if (!parts.length || parts.map(part => part[0]).join('') !== expression ||
            parts.some(part => !names.has(part[2].trim()))) {
          item.querySelector('[data-expr]').focus();
          throw new Error(label + '的公式须使用基础指标名称，以 + 或 - 连接。');
        }
        nextFormulas[key] = {label, terms:parts.map(part => part[1] + names.get(part[2].trim()))};
      }
      const saved = await api(url, {owner:values.owner, revision, metrics, formulas:nextFormulas,
        alert_thresholds:nextThresholds, use_as_default:selectedReport === 'workspace'});
      detail = saved;
      await syncRevisions();
      render();
      toast('指标已保存');
    });
    const form = document.getElementById('rec-form');
    form.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (button?.hasAttribute('data-remove')) {
        button.closest('[data-rule]').remove();
      } else if (button?.dataset.add) {
        const list = form.querySelector('#' + button.dataset.add);
        list.insertAdjacentHTML('beforeend', row(newKey(), '', button.dataset.add === 'rec-base' ? undefined : ''));
        list.lastElementChild.querySelector('input').focus();
      } else return;
      form.querySelector('[data-formula-count]').textContent = form.querySelector('#rec-formulas').childElementCount;
    });
  }

  function recordDialog(record, baseline = false, returnToIssue) {
    const editable = !baseline && canWrite();
    const disabled = editable ? '' : ' disabled';
    const textInput = (name, label, type='text') => '<label class="field">' + esc(label) +
      '<input name="' + name + '" type="' + type + '" value="' + esc(record[name]) + '"' + disabled + '></label>';
    const select = (name, label, entries) => '<label class="field"><span class="field-label">' + esc(label) + '</span><select name="' + name +
      '"' + disabled + '>' + entries.map(([id, value]) => option(id, value, record[name] || '')).join('') + '</select></label>';
    const targets = detail.targets.map(target => [target.id, target.label + (targetLevels[target.level] ?
      ' · ' + targetLevels[target.level] : '')]);
    const sourceName = baseline ? 'SOP 基准' : detail.sources.find(source => source.id === record.source_id)?.name;
    const original = '<div class="rec-full"><strong>来源</strong><div>' + esc(sourceName || '—') + ' · ' + esc(record.source_ref) + '</div>' +
      (record.as_of ? '<small>资料日期 ' + esc(record.as_of) + '</small>' : '') +
      '<pre class="rec-evidence">' + esc(record.original_text || '—') + '</pre></div>';
    const warnings = (record.warnings || []).length ? '<div class="rec-full rec-warnings">' +
      record.warnings.map(warning => '<div>' + esc(warning) + '</div>').join('') + '</div>' : '';
    const errors = (record.confirmation_errors || []).map(error => '<div>' + esc(error) + '</div>').join('');
    const fields = original + (errors ? '<div class="rec-full rec-warnings">' + errors + '</div>' : '') + warnings +
      select('target_id', '车型', [['', '未关联' + (record.model ? ' · ' + record.model : '')], ...targets]) +
      select('metric', '指标', [['', '请选择'], ...Object.entries(detail.metrics)]) +
      (editable ? textInput('period', '对账月份', 'month') : textInput('period', '资料期间')) +
      textInput('quantity', '数量', 'number') + textInput('location', '库区') + textInput('batch', '车辆批次') +
      select('scope', '范围', [['total', '合计'], ['detail', '明细']]) +
      select('status', '状态', Object.entries(statusNames)) + (editable ? ownerInput() : '');
    formDialog('核对记录', fields, '保存', async values => {
      const {owner, ...changes} = values;
      changes.granularity = 'month';
      changes.quantity = values.quantity === '' ? null : Number(values.quantity);
      await saveChanges([{id:record.id, ...changes}], owner);
    }, {editable, onBack:returnToIssue, afterSave:returnToIssue, confirmPending:editable && record.status === 'pending'});
  }

  async function saveChanges(changes, owner) {
    detail = await api(roundPath() + '/records', {revision:detail.revision, owner, changes});
    selectedRecords.clear();
    await syncRevisions();
    render();
    toast('记录已更新');
  }

  function openSourceRecords(id, nextStatus) {
    sourceFilter = id;
    status = nextStatus;
    view = 'records';
    clearSelection();
    render();
    host.querySelector('.rec-steps [data-id="records"]')?.focus();
  }

  function bulk(nextStatus) {
    if (!selectedRecords.size) return toast('请选择记录', true);
    const confirming = nextStatus === 'confirmed';
    const selected = filteredRecords(brandScope()).filter(record => selectedRecords.has(record.id));
    if (selected.length !== selectedRecords.size) {
      clearSelection();
      render();
      return toast('记录已变化，请重新选择', true);
    }
    const eligible = confirming ? selected.filter(record => !record.confirmation_errors?.length) : selected;
    const skipped = selected.length - eligible.length;
    if (!eligible.length) return toast('所选记录均有待补齐字段', true);
    const changes = eligible.map(record => ({id:record.id, status:nextStatus}));
    const label = confirming ? '确认' : '排除';
    const note = skipped ? '<p class="rec-full rec-count">另有 ' + skipped + ' 条待补齐，仍保留在待确认</p>' : '';
    formDialog(label + ' ' + changes.length + ' 条记录', note + ownerInput(), label,
      values => saveChanges(changes, values.owner));
  }

  async function sourceDialog(id) {
    const selected = detail.id;
    const sourcePath = roundPath() + '/sources/' + encodeURIComponent(id);
    const source = await api(sourcePath);
    if (!isActive() || detail?.id !== selected) return;
    const raw = source.raw_text ? '<pre class="rec-evidence">' + esc(source.raw_text) + '</pre>' : '';
    const hasRecords = detail.records.some(record => record.source_id === id);
    openDialog('<h2>' + esc(source.name) + '</h2><div class="rec-count">' +
      esc(sourceNames[source.type] || source.type) + ' · 导入于 ' + esc(date(source.created_at)) +
      (source.as_of ? ' · 资料日期 ' + esc(source.as_of) : '') +
      '</div>' + raw + '<div class="dialog-actions">' +
      (hasRecords ? '<button type="button" class="button" data-rec-source-records>查看记录</button>' : '') +
      (source.has_file ? '<button type="button" class="button" data-rec-source-download>下载原件</button>' : '') + '</div>');
    document.querySelector('[data-rec-source-records]')?.addEventListener('click', () => {
      closeDialog();
      openSourceRecords(id, '');
    });
    document.querySelector('[data-rec-source-download]')?.addEventListener('click', async event => {
      try { await download(sourcePath + '/download', source.name, event.currentTarget); }
      catch (error) { toast(error.message, true); }
    });
  }

  async function summaryDialog(button) {
    const selected = detail.id;
    const url = roundPath() + '/summary';
    button.disabled = true;
    try {
      const response = await serviceFetch(url);
      if (!response.ok) throw new Error('读取摘要失败，请重试。');
      const text = await response.text();
      if (!isActive() || detail?.id !== selected) return;
      openDialog('<h2>例会摘要</h2><pre class="rec-evidence rec-summary">' + esc(text) +
        '</pre><div class="dialog-actions"><button type="button" class="button" data-rec-summary-download>下载摘要</button></div>');
      document.querySelector('[data-rec-summary-download]').addEventListener('click', async event => {
        try { await download(url, 'SOP对账摘要.txt', event.currentTarget); }
        catch (error) { toast(error.message, true); }
      });
    } finally {
      button.disabled = false;
    }
  }

  function issueDialog(id, scopedIssues) {
    const issue = scopedIssues?.find(item => item.id === id) || detail.result.issues.find(item => item.id === id);
    if (!issue) return;
    const ids = new Set(issue.record_ids || []);
    const group = detail.result.groups.find(item => item.key && item.key === issue.group_key);
    const groupName = group && (detail.targets.find(target => target.id === group.target_id)?.label || group.model);
    const scope = [groupName, group?.period, group && (group.location || '全部仓库'), captureTime()].filter(Boolean).join(' · ');
    const baselines = new Set(detail.baseline_records || []);
    const records = [...baselines, ...detail.records].filter(record => ids.has(record.id));
    const returnToIssue = () => {
      const remaining = detail.result.issues.find(item => item.type === issue.type && item.view === issue.view && item.group_key === issue.group_key &&
        item.record_ids.length === ids.size && item.record_ids.every(recordId => ids.has(recordId)));
      if (remaining) issueDialog(remaining.id);
    };
    openDialog('<h2>' + esc(issue.title) + '</h2>' + (scope ? '<div class="rec-count">' + esc(scope) + '</div>' : '') +
      '<p class="rec-wrap">' + esc(issue.detail) + '</p>' + (records.length ? '<ul class="rec-issue-records">' + records.map((record, index) => '<li>' +
        esc([baselines.has(record) ? 'SOP 基准' : detail.sources.find(source => source.id === record.source_id)?.name,
          record.model, record.period, detail.metrics[record.metric], fmt(record.quantity),
          record.as_of && '资料日期 ' + record.as_of, record.source_ref]
          .filter(Boolean).join(' · ')) + ' <button type="button" class="button small" data-rec-issue-record="' +
        index + '">' + (canWrite() && !baselines.has(record) ? '核对' : '查看') + '</button></li>').join('') + '</ul>' : ''));
    for (const button of document.querySelectorAll('[data-rec-issue-record]')) {
      button.addEventListener('click', () => {
        const record = records[Number(button.dataset.recIssueRecord)];
        closeDialog();
        recordDialog(record, baselines.has(record), returnToIssue);
      });
    }
  }

  function cellDialog(index, key) {
    const entry = cellEntries[Number(index)], def = cellContext?.defs.get(key);
    if (!entry || !def) return;
    const {group} = entry;
    const issues = relatedIssues(entry.issues, key, group, cellContext);
    if (key === 'plan_difficulty' || def.progress) {
      if (group.plan_difficulty) openDialog(difficultyDialog(group.plan_difficulty, group.period, esc, captureTime()));
      return;
    }
    const sections = [];
    const comparison = def.latest || def.opening || def.actual || def.weekly || (group.opening && forecastResults.includes(key));
    if (def.latest) {
      const version = group.plan_difficulty && planVersion(group.plan_difficulty);
      if (version) sections.push('<p>' + esc(version) + '</p>');
    } else if (comparison) {
      const row = group.plan_difficulty, basis = group.opening;
      const forecast = group.forecast_basis?.[key];
      const lines = [
        !def.actual && basis?.cutoff && '上月末冻结时点 ' + basis.cutoff,
        !def.actual && basis?.snapshot_id && 'SOP 自动快照 #' + basis.snapshot_id,
        forecast?.locked_orders != null && row?.cutoff && '锁单' + lockDate(row),
        (def.actual || forecast?.locked_orders != null) && lockFileTime(row),
        def.actual && row?.lock_source, def.actual && row?.reason,
        def.actual && row?.locked == null && group.unknown_lock_cutoff && group.values?.locked_orders != null &&
          '来源月表 ' + fmt(group.values.locked_orders) + ' 台 · 未确认完整统计周期',
        def.formula && group.calculated?.[key] == null && def.label + ' = ' + def.formula.replace(forecastPrefix(detail.formulas[key]), ''),
      ].filter(Boolean);
      sections.push(...lines.map(text => '<p>' + esc(text) + '</p>'));
    }
    const {sliceItems, showPlanChange, formulas, byTarget} = cellContext;
    const value = def.value(group), badge = def.badge?.(group) || '', note = def.note?.(group) || '';
    const scope = [group.period, group.location || '全部仓库'].join(' · ');
    if (!comparison && def.formula && formulas[key]?.terms && !formulas[key].basis) {
      const inputs = new Map();
      for (const term of new Set(formulas[key].terms.map(term => term.slice(1)))) {
        const day = versionDate(group, term);
        if (!inputs.has(day)) inputs.set(day, []);
        inputs.get(day).push(detail.metrics[term] || term);
      }
      sections.push('<section class="rec-detail-section"><h3>计算依据 · 资料日期</h3><ul class="rec-detail-list">' +
        [...inputs].map(([day,names]) => '<li><span>' + esc(names.join('、')) + '</span><strong>' +
          esc(day) + '</strong></li>').join('') + '</ul></section>');
    }
    if (key === 'sop_plan' && showPlanChange && group.plan_change) {
      sections.push('<section class="rec-detail-section"><h3>' + esc(formulas.plan_change?.label || '计划量改动') + '</h3><ul class="rec-detail-list">' +
        planComparisons.map(([id, label]) => {
          const item = group.plan_change[id];
          if (!item) return '<li><span>' + esc(label) + '</span><strong class="rec-delta-flat">—</strong></li>';
          const difference = item.delta > 0 ? '+' + fmt(item.delta) : fmt(item.delta);
          const tone = item.delta > 0 ? 'rec-delta-up' : item.delta < 0 ? 'rec-delta-down' : 'rec-delta-flat';
          const baseLevel = {1:'一级计委', 2:'二级计委', 3:'三级计委'}[item.level] || item.level;
          const level = item.level === 3 && item.brand ? item.brand + baseLevel : baseLevel;
          const context = [item.meeting_date ? '会议日 ' + item.meeting_date : item.month, level].filter(Boolean).join(' · ');
          return '<li><span>' + esc(label) + '<small>' + esc(context) + '</small></span><strong class="' + tone + '">' + esc(difference) +
            '</strong><small>本次 ' + esc(fmt(group.current_sop_plan)) + ' − 结论 ' + esc(fmt(item.plan)) + '</small></li>';
        }).join('') + '</ul></section>');
    }
    const rows = sliceItems(group, key, comparison, def.latest);
    if (rows.length) sections.push('<section class="rec-detail-section"><h3>' +
      (comparison ? '其他资料版本 · 资料日期' : '资料日期与版本') + '</h3><ul class="rec-detail-slices">' +
      rows.join('') + '</ul></section>');
    const observable = selectedReport === 'workspace' && group.key && group.target_id && observedMetrics.includes(key);
    if (observable) sections.push('<section class="rec-detail-section" data-observe-metric="' + esc(key) + '" data-observe-group="' +
      esc(group.key) + '"><h3>快照观测</h3><div data-observations aria-live="polite"></div></section>');
    if (issues.length) sections.push('<section class="rec-detail-section"><h3>关联异常</h3><div class="rec-detail-issues">' +
      issues.map(issue => '<button type="button" class="button small rec-chip ' +
        severity(issue) + '" data-rec-cell-issue="' +
        esc(issue.id) + '" title="' + esc(issue.detail) + '">' + esc(issue.title) + '</button>').join('') + '</div></section>');
    const text = def.signed && value > 0 ? '+' + fmt(value) : fmt(value);
    openDialog('<div class="rec-detail"><h2>' + esc(byTarget.get(group.target_id) || group.model) + '</h2><div class="rec-count">' +
      esc(scope) + '<br>' + esc(captureTime()) + '</div><div class="rec-detail-value' + (def.tone?.(group) || '') + '"><span>' + esc(def.label) + '</span><strong>' +
      (badge || esc(text)) + '</strong>' + (note ? '<small>' + esc(note) + '</small>' : '') + '</div>' +
      (sections.join('') || '<p class="rec-count">暂无取数来源明细。</p>') + '</div>');
    const root = globalThis.document?.querySelector('.rec-detail');
    root?.addEventListener('click', event => {
      const target = event.target.closest('button');
      if (target?.dataset.recCellIssue) {
        closeDialog();
        issueDialog(target.dataset.recCellIssue, issues);
      } else if (target?.dataset.rec === 'retry-observations') {
        loadObservations(target.closest('[data-observe-metric]'));
      }
    });
    const box = root?.querySelector('[data-observe-metric]');
    if (box) loadObservations(box);
  }

  async function addSource() {
    if (!serviceWritable()) return;
    const report = selectedReport, previous = detail;
    const fromHistory = report !== 'workspace';
    const [{openImportDialog}, current] = await Promise.all([
      import('./reconcile_ingest/dialog.mjs?v=versions-1'), fromHistory ? api(path('workspace')) : detail,
    ]);
    if (!isActive() || previous !== detail || report !== selectedReport || !serviceWritable()) return;
    await openImportDialog({
      openDialog, closeDialog, api, metrics:current.metrics, currentMonth, currentDate, fromHistory,
      owner:getOwner(), ownerReadOnly:isOwnerLocked(), esc, toast,
      getRound:() => api(path('workspace')),
      onImported(updated, operator) {
        rememberOwner(operator);
        void syncRevisions();
        if (!isActive() || selectedReport !== report) return;
        const existing = new Set(current.sources.map(source => source.id));
        const newSources = updated.sources.filter(source => !existing.has(source.id));
        ++request;
        selectedReport = 'workspace';
        selectedBrand = '';
        resetResults();
        detail = updated;
        if (!updated.added_records) {
          if (updated.added_sources) {
            view = 'sources';
            clearSelection();
          }
          render();
          return;
        }
        openSourceRecords(newSources.length === 1 ? newSources[0].id : '', 'pending');
      },
    });
  }

  host.addEventListener('keydown', event => {
    const tab = event.target.closest('[role="tab"]');
    if (!tab || !['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
    event.preventDefault();
    const tabs = [...host.querySelectorAll('[role="tab"]:enabled')];
    let next = tabs.indexOf(tab) + (event.key === 'ArrowRight' ? 1 : -1);
    if (event.key === 'Home') next = 0;
    if (event.key === 'End') next = tabs.length - 1;
    tabs[(next + tabs.length) % tabs.length]?.click();
  });

  async function selectReport(report, nextView = 'results') {
    selectedReport = report;
    resetResults();
    view = nextView;
    sourceFilter = '';
    await load();
  }

  function observationList(items, group, metric) {
    if (!items.length) return '<small>暂无快照观测</small>';
    const basisLabels = {snapshot:'快照观测日', system:'计划变更日', source:'锁单来源截止日'};
    const byDay = new Map();
    for (const item of items) {
      const day = item.as_of || '';
      if (!byDay.has(day)) byDay.set(day, {quantities:new Map(), conflict:false});
      const entry = byDay.get(day);
      entry.conflict ||= !!item.conflict;
      if (!entry.quantities.has(item.quantity)) entry.quantities.set(item.quantity, new Set());
      const basis = basisLabels[item.date_basis] || '取数日期';
      const observedOn = item.observed_at?.slice(0, 10);
      const origin = [basis + ' ' + (day || '未注明'), item.report_name || item.report_id, item.source_ref,
        observedOn && (item.date_basis !== 'snapshot' || observedOn !== day) ? '快照观测日 ' + observedOn : '',
        item.partial ? '部分覆盖' : ''].filter(Boolean);
      entry.quantities.get(item.quantity).add(origin.join(' · '));
    }
    const slices = group.time_slices?.[metric]?.slices || [];
    const rows = [];
    for (const [day, entry] of byDay) {
      const values = new Set([...entry.quantities.keys()].filter(value => value != null));
      const current = slices.find(slice => slice.as_of === day);
      if (current?.quantity != null) values.add(current.quantity);
      const conflict = day && (entry.conflict || values.size > 1);
      for (const [quantity, origins] of entry.quantities) {
        rows.push('<li>' + esc(fmt(quantity)) + (conflict ? ' <span class="badge warn">同日数值不同，待核对</span>' : '') +
          [...origins].map(origin => '<small>' + esc(origin) + '</small>').join('') + '</li>');
      }
    }
    return '<ul>' + rows.join('') + '</ul>';
  }

  async function loadObservations(box) {
    if (!box || box.open === false || !isActive() || selectedReport !== 'workspace' || ['ready','loading'].includes(box.dataset.observationState)) return;
    const current = detail, ticket = request, metric = box.dataset.observeMetric;
    const group = current?.result.groups.find(item => item.key === box.dataset.observeGroup);
    if (!group || !observedMetrics.includes(metric)) return;
    const panel = box.querySelector('[data-observations]');
    const query = new URLSearchParams({target:group.target_id,period:group.period,metric,location:group.location || ''});
    const stillCurrent = () => box.isConnected && isActive() && selectedReport === 'workspace' && detail === current && request === ticket;
    box.dataset.observationState = 'loading';
    panel.textContent = '正在读取快照观测…';
    try {
      const response = await api(path('workspace') + '/observations?' + query);
      if (!stillCurrent()) return;
      panel.innerHTML = observationList(response.observations, group, metric);
      box.dataset.observationState = 'ready';
    } catch (error) {
      if (!stillCurrent()) return;
      panel.innerHTML = '<small>' + esc(error.message) + '</small>' + action('retry-observations', '重新读取');
      box.dataset.observationState = 'error';
    }
  }

  async function onClick(event) {
    const button = event.target.closest('button[data-rec]');
    if (!button || !isActive()) return;
    const {rec, id} = button.dataset;
    try {
      if (rec === 'retry') await load();
      else if (rec === 'retry-observations') await loadObservations(button.closest('[data-observe-metric]'));
      else if (rec === 'save-batch') saveBatch();
      else if (rec === 'supplement' && isMonthly() && detail.status === 'pending' && serviceWritable()) await selectReport('workspace', 'sources');
      else if (rec === 'finalize') finalizeMonth();
      else if (rec === 'metrics') editMetrics();
      else if (rec === 'import') await addSource();
      else if (rec === 'source') await sourceDialog(id);
      else if (rec === 'source-pending') openSourceRecords(id, 'pending');
      else if (rec === 'cell') cellDialog(...id.split(':'));
      else if (rec === 'record') recordDialog(detail.records.find(record => record.id === id));
      else if (rec === 'issue') issueDialog(id, cellEntries.flatMap(entry => entry.issues));
      else if (rec === 'export') await download(roundPath() + '/export', 'SOP资料对账.xlsx', button);
      else if (rec === 'summary') await summaryDialog(button);
      else if (rec === 'confirm-selected') bulk('confirmed');
      else if (rec === 'exclude-selected') bulk('excluded');
      else if (rec === 'select-page') {
        const checks = [...host.querySelectorAll('[data-rec-select]')];
        const select = !checks.length || !checks.every(check => check.checked);
        for (const check of checks) {
          check.checked = select;
          if (select) selectedRecords.add(check.dataset.recSelect);
          else selectedRecords.delete(check.dataset.recSelect);
        }
        showSelection();
      } else if (rec === 'clear-selection') {
        selectedRecords.clear();
        for (const check of host.querySelectorAll('[data-rec-select]')) check.checked = false;
        showSelection();
      } else if (rec === 'show-issues') {
        resetResults();
        if (Object.hasOwn(resultViews, id)) resultFilter = id;
        onlyIssues = true;
        render();
        host.querySelector('[data-rec-change="only-issues"]')?.focus();
      } else if (rec === 'toggle-basis') {
        basisOpen = !basisOpen;
        const panel = host.querySelector('#rec-basis-detail');
        const toggle = host.querySelector('[data-rec="toggle-basis"]');
        if (panel && 'hidden' in panel && toggle?.setAttribute) {
          panel.hidden = !basisOpen;
          toggle.setAttribute('aria-expanded', String(basisOpen));
        } else {
          render();
        }
      } else if (rec === 'view' || rec === 'result-filter') {
        if (rec === 'view') {
          if (id === 'records') {
            status = 'pending';
            sourceFilter = '';
          }
          view = id;
        } else {
          resultFilter = id;
          basisOpen = false;
        }
        clearSelection();
        render();
        host.querySelector('[data-rec="' + rec + '"][data-id="' + id + '"]')?.focus();
      } else if (rec === 'next' || rec === 'previous') {
        pageNumber += rec === 'next' ? 1 : -1;
        render();
        (host.querySelector('[data-rec="' + rec + '"]') || host.querySelector('.rec-pager button'))?.focus();
      }
    } catch (error) {
      toast(error.message, true);
    }
  }

  async function onChange(event) {
    if (!isActive()) return;
    const root = event.currentTarget || host;
    const {recChange, recSelect} = event.target.dataset;
    if (recSelect) {
      if (event.target.checked) selectedRecords.add(recSelect);
      else selectedRecords.delete(recSelect);
      showSelection();
    } else if (recChange) {
      if (recChange === 'report') {
        await selectReport(event.target.value);
      } else {
        clearSelection();
        if (recChange === 'brand') {
          selectedBrand = event.target.value;
          resultTarget = '';
          sourceFilter = '';
        }
        else if (recChange === 'status') status = event.target.value;
        else if (recChange === 'only-issues') { onlyIssues = event.target.checked; issueCategory = ''; }
        else if (recChange === 'issue-category') issueCategory = event.target.value;
        else if (recChange === 'show-empty') showEmpty = event.target.checked;
        else if (recChange === 'result-target') resultTarget = event.target.value;
        else if (recChange === 'result-month') resultMonth = event.target.value;
        else sourceFilter = event.target.value;
        render();
      }
      if (isActive()) root.querySelector('[data-rec-change="' + recChange + '"]')?.focus();
    }
  }

  for (const root of [host, tools]) {
    root?.addEventListener('click', onClick);
    root?.addEventListener('change', onChange);
  }
  return {load, pollDraft};
}
