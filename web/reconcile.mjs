const ROOT = '/api/reconcile';
const PAGE_SIZE = 100;
const statusNames = {pending:'待确认', confirmed:'已确认', excluded:'已排除'};
const sourceNames = {excel:'Excel', text:'消息', image:'截图', shared:'共享 Excel'};
const grainNames = {month:'月', week:'周', day:'日'};
const targetLevels = {summary:'汇总车型', model:'单代际', generation:'单代际', version:'版本'};
const stockFields = ['opening_stock', 'inbound_actual', 'locked_orders', 'adjustments', 'closing_stock'];
const preferredMetrics = ['sop_plan', 'locked_orders', 'supply_plan', 'inbound_actual', 'demand_plan', 'transit', 'inbound_forecast', 'opening_stock', 'adjustments', 'closing_stock'];
const importEntries = [['shared', '共享 Excel'], ['excel', '本地 Excel'], ['text', '粘贴消息'], ['image', '导入截图']];
const resultViews = {
  locks: {label:'计划与锁单', metrics:['sop_plan', 'demand_plan', 'locked_orders', 'inbound_actual']},
  supply: {label:'计划与供应', metrics:['sop_plan', 'supply_plan']},
  stock: {label:'库存平衡', metrics:stockFields},
  all: {label:'全部指标'},
};
const path = id => ROOT + '/' + encodeURIComponent(id);

function importMonths(records, fallback) {
  const months = [];
  for (const record of records) {
    const month = (record.period || '').slice(0, 7);
    if (!/^(?:19|20|21)\d{2}-(?:0[1-9]|1[0-2])$/.test(month)) continue;
    months.push(month);
    if (record.granularity === 'week' && /^\d{4}-\d{2}-\d{2}$/.test(record.period)) {
      const end = new Date(record.period + 'T00:00:00Z');
      if (Number.isNaN(end.getTime())) continue;
      end.setUTCDate(end.getUTCDate() + 6);
      if (end.getUTCFullYear() <= 2199) months.push(end.toISOString().slice(0, 7));
    }
  }
  months.sort();
  const start = months[0] || fallback, end = months.at(-1) || fallback;
  const monthNumber = value => Number(value.slice(0, 4)) * 12 + Number(value.slice(5));
  if (monthNumber(end) - monthNumber(start) >= 60) throw new Error('资料跨度超过 60 个月，请按期间拆分导入。');
  return [start, end];
}

export function createReconcilePage({
  host, api, serviceFetch, openDialog, closeDialog, toast, esc, fmt, dateText,
  isActive, getOwner, canWrite, rememberOwner, isOwnerLocked = () => false,
}) {
  let rounds = [], snapshots = [], currentMonth = '', metrics = {}, detail = null, selectedRound = '';
  let view = 'sources', status = 'pending', resultFilter = 'locks', sourceFilter = '', resultTarget = '';
  let defaults = null, selectedMonth = '';
  let request = 0, pageNumber = 0, selectedRecords = new Set();

  const option = (value, label, chosen) =>
    '<option value="' + esc(value) + '"' + (String(value) === String(chosen) ? ' selected' : '') + '>' + esc(label) + '</option>';
  const action = (key, label, {id='', primary=false, write=false, disabled=false, title=''}={}) =>
    '<button type="button" class="button small' + (primary ? ' primary' : '') +
    '" data-rec="' + esc(key) + '"' + (id ? ' data-id="' + esc(id) + '"' : '') +
    (title ? ' title="' + esc(title) + '"' : '') + (disabled || (write && !canWrite()) ? ' disabled' : '') + '>' + esc(label) + '</button>';
  const statusBadge = (value, blocked) => '<span class="badge ' +
    (value === 'pending' ? (blocked ? 'warn' : 'neutral') : value === 'confirmed' ? 'good' : 'neutral') + '">' +
    esc(value === 'pending' ? (blocked ? '待补全' : '可确认') : statusNames[value]) + '</span>';
  const cell = value => '<td>' + esc(value ?? '—') + '</td>';
  const numericCell = value => '<td class="rec-number">' + esc(fmt(value)) + '</td>';
  const date = value => value ? dateText(value) : '—';
  const roundPath = () => path(detail.id);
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

  function emptyState(label, control = '') {
    return '<div class="empty-state rec-empty"><span>' + esc(label) + '</span>' + control + '</div>';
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
    const columns = headers.map(label => '<th scope="col">' + esc(label) + '</th>').join('');
    const body = rows.length ? rows.join('') : '<tr><td class="empty-state compact" colspan="' +
      headers.length + '">' + esc(emptyLabel) + '</td></tr>';
    return '<div class="table-scroll" tabindex="0"><table class="rec-table' + (pinActions ? ' rec-table-actions' : '') + '"><thead><tr>' +
      columns + '</tr></thead><tbody>' + body + '</tbody></table></div>';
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

  function sourcesTable() {
    const counts = new Map();
    for (const record of detail.records) {
      const count = counts.get(record.source_id) || {total:0, pending:0};
      count.total++;
      if (record.status === 'pending') count.pending++;
      counts.set(record.source_id, count);
    }
    const byId = new Map(detail.sources.map(source => [source.id, source]));
    const rows = visiblePage(detail.sources).map(source => {
      const count = counts.get(source.id) || {total:0, pending:0};
      const previous = byId.get(source.previous_id);
      const name = '<td><strong>' + esc(source.name) + '</strong>' +
        (previous ? '<small>上版 ' + esc(previous.name) + ' · ' + esc(date(previous.created_at)) + '</small>' : '') + '</td>';
      return '<tr>' + name + cell(sourceNames[source.type] || source.type) +
        cell(date(source.created_at)) + cell(source.owner || '—') + numericCell(count.total) +
        '<td class="rec-number">' + (count.pending ? action('source-pending', '核对 ' + count.pending + ' 条', {id:source.id}) : '0') +
        '</td><td>' + action('source', '查看原始资料', {id:source.id}) + '</td></tr>';
    });
    return table(['资料名称', '类型', '导入时间', '操作人', '记录数', '待确认', '操作'], rows, '暂无资料', {pinActions:true}) +
      pager(detail.sources.length);
  }

  function inbox() {
    const imports = '<div class="rec-imports" role="group" aria-label="添加资料">' +
      importEntries.map(([id, label]) => action('import', label, {id, write:true})).join('') + '</div>';
    return imports + (detail?.sources.length ? sourcesTable() : emptyState('暂无导入资料'));
  }

  function filteredRecords() {
    return detail.records.filter(record =>
      (!status || record.status === status) && (!sourceFilter || record.source_id === sourceFilter));
  }

  function recordsTable() {
    if (!detail?.records.length) return emptyState('暂无待确认记录', action('view', '打开收件箱', {id:'sources'}));
    const byId = new Map(detail.sources.map(source => [source.id, source]));
    const byTarget = new Map(detail.targets.map(target => [target.id, target.label]));
    const records = filteredRecords();
    const rows = visiblePage(records).map(record => {
      const source = byId.get(record.source_id);
      const name = byTarget.get(record.target_id) || [record.model, record.variant].filter(Boolean).join(' / ');
      const check = '<td><input type="checkbox" data-rec-select="' + esc(record.id) +
        '" aria-label="' + esc('选择记录 ' + (name || record.source_ref || '')) + '"' +
        (selectedRecords.has(record.id) ? ' checked' : '') + (!canWrite() ? ' disabled' : '') + '></td>';
      const errors = record.confirmation_errors || [];
      return '<tr>' + check + cell(name || '未关联') + cell(detail.metrics[record.metric] || '—') +
        '<td>' + esc(record.period || '未识别') + (record.location ? '<small>' + esc(record.location) + '</small>' : '') + '</td>' +
        numericCell(record.quantity) + '<td>' + statusBadge(record.status, errors.length) +
        (record.status === 'pending' && errors.length ? '<small class="rec-review-error" title="' +
          esc(errors.join('；')) + '">' + esc(errors[0]) + (errors.length > 1 ? ' 等 ' + errors.length + ' 项' : '') + '</small>' : '') + '</td>' +
        '<td>' + (source ? action('source', source.name, {id:source.id}) : '—') +
        '<small>' + esc(record.source_ref || '') + '</small></td>' +
        '<td>' + action('record', canWrite() ? '核对' : '查看', {id:record.id}) + '</td></tr>';
    });
    const filters = '<div class="rec-row rec-filter"><label class="field inline-field">状态<select data-rec-change="status">' +
      option('', '全部', status) + Object.entries(statusNames).map(([id, name]) => option(id, name, status)).join('') +
      '</select></label><label class="field inline-field">资料<select data-rec-change="source">' +
      option('', '全部', sourceFilter) + detail.sources.map(source => option(source.id, source.name, sourceFilter)).join('') +
      '</select></label><span class="rec-count">' + records.length + ' 条</span><div class="rec-actions">' +
      '<span class="rec-count" data-rec-selected-count aria-live="polite">已选 ' + selectedRecords.size + '</span>' +
      action('select-page', rows.length && visiblePage(records).every(record => selectedRecords.has(record.id)) ? '取消本页' : '全选本页', {write:true, disabled:!records.length}) +
      action('clear-selection', '清空选择', {write:true, disabled:!selectedRecords.size}) +
      action('confirm-selected', '确认所选', {primary:true, write:true, disabled:!selectedRecords.size}) +
      action('exclude-selected', '排除所选', {write:true, disabled:!selectedRecords.size}) + '</div></div>';
    if (status === 'pending' && !records.length) {
      if (sourceFilter && detail.records.some(record => record.status === 'pending')) {
        return filters + emptyState('该资料没有待确认记录', action('view', '查看全部待确认', {id:'records'}));
      }
      const hasIssues = detail.result?.issues?.length;
      return filters + emptyState('暂无待确认记录', action('view', hasIssues ? '核对异常' : '查看对账结果', {id:hasIssues ? 'issues' : 'results'}));
    }
    return filters + table(['选择', '车型', '指标', '期间 / 库区', '数量', '核对状态', '原始资料', '操作'],
      rows, '没有符合条件的记录', {pinActions:true}) + pager(records.length);
  }

  function groupsTable() {
    const viewMetrics = resultViews[resultFilter].metrics;
    const rule = resultFilter === 'stock' ? detail?.formulas?.expected_closing : resultFilter === 'supply' ? detail?.formulas?.supply_gap : null;
    const scope = rule ? [...new Set([...viewMetrics, ...rule.terms.map(term => term.slice(1))])] : viewMetrics;
    const hasMetric = (group, key) => group.record_ids?.[key]?.length ||
      group.values?.[key] != null || group.baseline_values?.[key] != null;
    const groups = (detail?.result?.groups || []).filter(group =>
      (!resultTarget || group.target_id === resultTarget) && (!scope || scope.some(key => hasMetric(group, key))));
    const byTarget = new Map((detail?.targets || []).map(target => [target.id, target.label]));
    const labels = detail?.metrics || metrics;
    const metricKeys = scope?.filter(key => key in labels) || [...new Set([...preferredMetrics, ...Object.keys(labels)])].filter(key => key in labels &&
      (['sop_plan', 'locked_orders', 'supply_plan'].includes(key) || groups.some(group => hasMetric(group, key))));
    const showGap = resultFilter === 'all' || resultFilter === 'supply';
    const showStock = resultFilter === 'stock' || (resultFilter === 'all' &&
      groups.some(group => stockFields.some(key => hasMetric(group, key))));
    function gapNote(group) {
      if (resultFilter !== 'supply' || group.supply_gap != null || !hasMetric(group, 'supply_plan')) return '';
      const fields = (detail.formulas?.supply_gap?.terms || ['+sop_plan', '-supply_plan']).map(term => term.slice(1));
      if (fields.some(key => group.conflicts?.includes(key))) return '数值待核对';
      const missing = fields.filter(key => !hasMetric(group, key));
      if (missing.length) return '缺少同口径 ' + missing.map(key => labels[key]).join('、');
      if (fields.some(key => group.partial_baseline_metrics?.includes(key))) return '基准部分覆盖';
      return '合计范围不一致';
    }
    const formulas = detail?.formulas || {};
    const extra = resultFilter === 'all' ? Object.keys(formulas).filter(key => !['supply_gap', 'expected_closing'].includes(key)) : [];
    const rows = visiblePage(groups).map(group => '<tr>' +
      cell(byTarget.get(group.target_id) || group.model) +
      cell(group.period + (group.granularity === 'month' ? '' : ' · ' + (grainNames[group.granularity] || ''))) +
      cell(group.location || '全部仓库') +
      metricKeys.map(key => {
        const value = group.values?.[key], baseline = group.baseline_values?.[key];
        const partial = group.partial_baseline_metrics?.includes(key);
        const note = partial ? '基准部分覆盖' : value == null && baseline != null ? '基准 ' + fmt(baseline) : '';
        const display = group.conflicts?.includes(key) ? '<span class="badge warn">冲突</span>' : esc(fmt(value));
        return '<td class="rec-number">' + display + (note ? '<small>' + esc(note) + '</small>' : '') + '</td>';
      }).join('') +
      (showGap ? '<td class="rec-number' + (group.supply_gap > 0 ? ' rec-shortfall' : '') + '">' +
      esc(fmt(group.supply_gap)) + (gapNote(group) ? '<small>' + esc(gapNote(group)) + '</small>' : '') + '</td>' : '') +
      (showStock ? numericCell(group.balance?.expected_closing) + numericCell(group.balance?.difference) : '') + extra.map(key => numericCell(group.calculated?.[key])).join('') + '</tr>');
    return table(['车型', '期间', '库区', ...metricKeys.map(key => labels[key]), ...(showGap ? [formulas.supply_gap?.label || '供应缺口'] : []),
      ...(showStock ? [formulas.expected_closing?.label || '计算期末库存', '库存差额'] : []), ...extra.map(key => formulas[key].label)], rows, detail ? '暂无可对账数据' : '暂无对账数据') + pager(groups.length);
  }

  function issuesTable() {
    const byKey = new Map((detail?.result?.groups || []).map(group => [group.key, group]));
    const records = new Map([...(detail?.records || []), ...(detail?.baseline_records || [])].map(record => [record.id, record]));
    const issues = detail?.result?.issues || [];
    if (!issues.length) return emptyState('暂无异常');
    const rows = visiblePage(issues).map(issue => {
      const group = byKey.get(issue.group_key);
      const hasRecords = (issue.record_ids || []).some(id => records.has(id));
      return '<tr>' + cell(issue.title) + cell(group ? group.model + ' · ' + group.period : '—') +
        '<td class="rec-wrap">' + esc(issue.detail) + '</td><td>' +
        (hasRecords ? action('issue', '查看关联记录', {id:issue.id}) : '') + '</td></tr>';
    });
    return table(['异常', '车型 / 期间', '差异', '操作'], rows, '暂无异常', {pinActions:true}) + pager(issues.length);
  }

  function resultsTable() {
    if (!detail) return emptyState('暂无对账数据', action('baseline', '读取 SOP 基准', {write:true}));
    const targetIds = new Set((detail?.result?.groups || []).map(group => group.target_id));
    const targets = (detail?.targets || []).filter(target => targetIds.has(target.id));
    const toggles = '<div class="segmented rec-segmented" role="group" aria-label="对账项目">' +
      Object.entries(resultViews).map(([key, item]) => '<button type="button" data-rec="result-filter" data-id="' + key +
        '" aria-pressed="' + (resultFilter === key) + '">' + item.label + '</button>').join('') + '</div>';
    const picker = '<label class="field inline-field">车型<select data-rec-change="result-target">' +
      option('', '全部车型及版本', resultTarget) +
      targets.map(target => option(target.id, target.label, resultTarget)).join('') +
      '</select></label>';
    const snapshot = snapshots.find(item => String(item.id) === String(detail.snapshot_id));
    const baseline = snapshot ? '基准快照 · ' + snapshot.label : 'SOP 基准 · ' + date(detail.baseline_at);
    const tools = '<div class="rec-row rec-filter"><span class="rec-count">' + esc(baseline) + '</span>' +
      '<div class="rec-actions">' + action('baseline', '更新基准', {write:true}) +
      action('summary', '例会摘要') + '</div></div>';
    return tools + '<div class="rec-row rec-filter">' + toggles + picker + '</div>' + groupsTable();
  }

  function workflow(activeView) {
    const pending = detail?.records.filter(record => record.status === 'pending').length || 0;
    const steps = [
      ['sources', '资料', detail?.sources.length || 0, '份'],
      ['records', '待确认', pending, '条'],
      ['issues', '异常核对', detail?.result?.issues?.length || 0, '项'],
      ['results', '对账结果', detail?.result?.groups?.length || 0, '组'],
    ];
    return '<div class="rec-steps" role="tablist" aria-label="资料对账">' + steps.map(([key, label, count, unit]) => {
      const isCurrent = key === activeView;
      return '<button type="button" class="rec-step" data-rec="view" data-id="' + key +
        '" role="tab" id="rec-tab-' + key + '" aria-controls="rec-panel" aria-selected="' + isCurrent +
        '" tabindex="' + (isCurrent ? '0' : '-1') + '"' + '>' +
        '<span>' + label +
        '</span><span class="rec-step-count' + (count && (key === 'records' || key === 'issues') ? ' attention' : '') +
        '">' + count + ' ' + unit + '</span></button>';
    }).join('') + '</div>';
  }

  function render() {
    if (!isActive()) return;
    const periods = rounds.filter(item => item.start_month <= selectedMonth && item.end_month >= selectedMonth);
    const months = [...new Set([currentMonth, ...rounds.map(item => item.start_month)])].sort().reverse();
    const picker = '<label class="field inline-field">对账月份<input type="month" data-rec-change="month" list="rec-months" value="' +
      esc(selectedMonth) + '"></label><datalist id="rec-months">' + months.map(month => option(month, month, '')).join('') + '</datalist>';
    const history = periods.length > 1 ? '<label class="field inline-field">历史记录<select data-rec-change="round">' +
      periods.map(item => option(item.id, item.name + ' · ' + date(item.created_at), selectedRound)).join('') + '</select></label>' : '';
    const range = detail && detail.start_month !== detail.end_month ? '<span class="rec-period">' +
      esc(detail.start_month + ' 至 ' + detail.end_month) + '</span>' : '';
    const activeView = view;
    const primary = '<div class="rec-toolbar"><div class="rec-row rec-batch">' + picker + history + range +
      '</div><div class="rec-actions">' + action('metrics', '指标维护', {write:true}) +
      action('export', '导出 Excel', {disabled:!detail, title:detail ? '' : '有对账数据后可导出'}) + '</div></div>';
    const panels = {sources:inbox, records:recordsTable, results:resultsTable, issues:issuesTable};
    host.innerHTML = primary + workflow(activeView) + '<section class="card rec-card" role="tabpanel" id="rec-panel" tabindex="0" aria-labelledby="rec-tab-' + activeView + '">' + panels[activeView]() + '</section>';
  }

  async function load() {
    const ticket = ++request;
    if (isActive()) host.innerHTML = '<div class="loading-state" role="status"><span class="loading-spinner" aria-hidden="true"></span><strong>正在读取对账</strong></div>';
    try {
      const index = await api(ROOT);
      if (ticket !== request || !isActive()) return;
      rounds = index.rounds || [];
      snapshots = index.snapshots || [];
      currentMonth = index.current_month;
      metrics = index.metrics || {};
      defaults = {metrics, formulas:index.formulas, revision:index.defaults_revision};
      selectedMonth ||= currentMonth;
      const matches = rounds.filter(item => item.start_month <= selectedMonth && item.end_month >= selectedMonth);
      selectedRound = (matches.find(item => item.id === selectedRound) ||
        matches.find(item => item.start_month === item.end_month) || matches[0])?.id || '';
      const next = selectedRound ? await api(path(selectedRound)) : null;
      if (ticket !== request || !isActive()) return;
      detail = next;
      render();
    } catch (error) {
      if (ticket !== request || !isActive()) return;
      host.innerHTML = '<section class="card empty-state" role="alert"><strong>' + esc(error.message) +
        '</strong> ' + action('retry', '重新读取') + '</section>';
    }
  }

  function ownerInput() {
    if (isOwnerLocked()) return '<input type="hidden" name="owner" value="' + esc(getOwner()) + '">';
    return '<label class="field">操作人<input id="rec-owner" name="owner" maxlength="100" required value="' +
      esc(getOwner()) + '"></label>';
  }

  function snapshotPicker(value) {
    return '<label class="field">SOP 基准<select name="snapshot_id">' + option('', '当前 SOP 数据', value) +
      snapshots.map(item => option(item.id, (item.label || '历史快照') + ' · ' + date(item.cutoff), value)).join('') +
      '</select></label>';
  }

  function formDialog(title, fields, submitLabel, save, {editable=true, afterSave, onBack, confirmPending=false}={}) {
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

  async function openPeriod(start, end, owner, snapshotId) {
    const target = await api(ROOT, {start_month:start, end_month:end, owner, snapshot_id:snapshotId, reuse_period:true});
    selectedRound = target.id;
    selectedMonth = start;
    await load();
    if (detail?.id !== target.id) throw new Error('读取对账资料失败，请重试。');
    return detail;
  }

  function editMetrics() {
    const editingDefault = !detail;
    const {metrics: labels, formulas, revision} = detail || defaults;
    const url = (editingDefault ? path('defaults') : roundPath()) + '/metrics';
    const newKey = () => 'custom_' + Array.from(crypto.getRandomValues(new Uint32Array(3)), n => n.toString(36)).join('');
    function row(key, label, expression) {
      const formula = expression !== undefined;
      return '<div class="rec-rule-row" data-rule="' + esc(key) + '"><label class="field">' +
        (formula ? '计算指标' : '基础指标') + '<input data-label required maxlength="40" value="' + esc(label) + '"></label>' +
        (formula ? '<label class="field">公式<input data-expr required aria-label="加减公式" placeholder="指标名称 + 指标名称" value="' +
          esc(expression) + '"></label>' : '') +
        (key.startsWith('custom_') ? '<button type="button" class="button small" data-remove>移除</button>' : '') + '</div>';
    }
    const formulaRows = Object.entries(formulas).map(([key, rule]) => row(key, rule.label, rule.terms.map((term, i) =>
      (i === 0 && term[0] === '+' ? '' : term[0] + ' ') + labels[term.slice(1)]).join(' '))).join('');
    const group = (id, title, rows) => '<fieldset class="rec-rule-group"><legend>' + title + '</legend><div id="' +
      id + '">' + rows + '</div><button type="button" class="button" data-add="' + id + '">新增' + title + '</button></fieldset>';
    const fields = group('rec-base', '基础指标', Object.entries(labels).map(([key, label]) => row(key, label)).join('')) +
      group('rec-formulas', '计算指标', formulaRows) +
      (editingDefault ? '' : '<label class="checkbox-label"><input type="checkbox" name="template">用作以后月份的默认值</label>') + ownerInput();
    formDialog(editingDefault ? '默认指标维护' : '指标维护', fields, '保存', async values => {
      const metrics = {}, nextFormulas = {};
      for (const item of form.querySelectorAll('#rec-base [data-rule]')) {
        metrics[item.dataset.rule] = item.querySelector('[data-label]').value.trim();
      }
      const names = new Map(Object.entries(metrics).map(([key, name]) => [name, key]));
      // Keep formula references intact when a base metric is renamed in this edit.
      for (const [key, previous] of Object.entries(labels)) {
        if (key in metrics && !names.has(previous)) names.set(previous, key);
      }
      for (const item of form.querySelectorAll('#rec-formulas [data-rule]')) {
        const label = item.querySelector('[data-label]').value.trim();
        let expression = item.querySelector('[data-expr]').value.trim().replaceAll('＋', '+').replaceAll('－', '-');
        if (!/^[+-]/.test(expression)) expression = '+' + expression;
        const parts = [...expression.matchAll(/([+-])([^+-]+)/g)];
        if (!parts.length || parts.map(part => part[0]).join('') !== expression ||
            parts.some(part => !names.has(part[2].trim()))) {
          item.querySelector('[data-expr]').focus();
          throw new Error(label + '的公式须使用上方的基础指标名称，以 + 或 - 连接。');
        }
        nextFormulas[item.dataset.rule] = {label, terms:parts.map(part => part[1] + names.get(part[2].trim()))};
      }
      const saved = await api(url, {owner:values.owner, revision, metrics, formulas:nextFormulas, use_as_default:values.template === 'on'});
      if (editingDefault) await load();
      else { detail = saved; render(); }
      toast('指标已保存');
    });
    const form = document.getElementById('rec-form');
    form.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (button?.hasAttribute('data-remove')) button.closest('[data-rule]').remove();
      if (button?.dataset.add) {
        const list = form.querySelector('#' + button.dataset.add);
        list.insertAdjacentHTML('beforeend', row(newKey(), '', button.dataset.add === 'rec-base' ? undefined : ''));
        list.lastElementChild.querySelector('input').focus();
      }
    });
  }

  function changeBaseline() {
    formDialog('更新对账基准', snapshotPicker(detail?.snapshot_id || '') + ownerInput(), '更新',
      async values => {
        if (detail) detail = await api(roundPath() + '/baseline', {...values, revision:detail.revision});
        else await openPeriod(selectedMonth, selectedMonth, values.owner, values.snapshot_id);
        render();
        toast('对账基准已更新');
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
      '<pre class="rec-evidence">' + esc(record.original_text || '—') + '</pre></div>';
    const warnings = (record.warnings || []).length ? '<div class="rec-full rec-warnings">' +
      record.warnings.map(warning => '<div>' + esc(warning) + '</div>').join('') + '</div>' : '';
    const errors = (record.confirmation_errors || []).map(error => '<div>' + esc(error) + '</div>').join('');
    const fields = original + (errors ? '<div class="rec-full rec-warnings">' + errors + '</div>' : '') + warnings +
      select('target_id', '车型', [['', '未关联' + (record.model ? ' · ' + record.model : '')], ...targets]) +
      select('metric', '指标', [['', '请选择'], ...Object.entries(detail.metrics)]) +
      textInput('period', '期间') + select('granularity', '粒度', Object.entries(grainNames)) +
      textInput('quantity', '数量', 'number') + textInput('location', '库区') + textInput('batch', '车辆批次') +
      select('scope', '范围', [['total', '合计'], ['detail', '明细']]) +
      select('status', '状态', Object.entries(statusNames)) + (editable ? ownerInput() : '');
    formDialog('核对记录', fields, '保存', async values => {
      const {owner, ...changes} = values;
      changes.quantity = values.quantity === '' ? null : Number(values.quantity);
      await saveChanges([{id:record.id, ...changes}], owner);
    }, {editable, onBack:returnToIssue, afterSave:returnToIssue, confirmPending:editable && record.status === 'pending'});
  }

  async function saveChanges(changes, owner) {
    detail = await api(roundPath() + '/records', {revision:detail.revision, owner, changes});
    selectedRecords.clear();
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
    const selected = detail.records.filter(record => selectedRecords.has(record.id));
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
      if (!isActive() || detail?.id !== selected || view !== 'results') return;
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

  function issueDialog(id) {
    const issue = detail.result.issues.find(item => item.id === id);
    if (!issue) return;
    const ids = new Set(issue.record_ids || []);
    const baselineIds = new Set((detail.baseline_records || []).map(record => record.id));
    const records = [...(detail.baseline_records || []), ...detail.records].filter(record => ids.has(record.id));
    const returnToIssue = () => {
      const remaining = detail.result.issues.find(item => item.type === issue.type && item.group_key === issue.group_key &&
        item.record_ids.length === ids.size && item.record_ids.every(recordId => ids.has(recordId)));
      if (remaining) issueDialog(remaining.id);
    };
    openDialog('<h2>' + esc(issue.title) + '</h2><p class="rec-wrap">' + esc(issue.detail) +
      '</p><ul class="rec-issue-records">' + records.map(record => '<li>' +
        esc([baselineIds.has(record.id) ? 'SOP 基准' : detail.sources.find(source => source.id === record.source_id)?.name,
          record.model, record.period, detail.metrics[record.metric], fmt(record.quantity), record.source_ref]
          .filter(Boolean).join(' · ')) + ' <button type="button" class="button small" data-rec-issue-record="' +
        esc(record.id) + '">查看</button></li>').join('') + '</ul>');
    for (const button of document.querySelectorAll('[data-rec-issue-record]')) {
      button.addEventListener('click', () => {
        const record = records.find(item => item.id === button.dataset.recIssueRecord);
        closeDialog();
        recordDialog(record, baselineIds.has(record.id), returnToIssue);
      });
    }
  }

  async function addSource(initialKind) {
    if (!canWrite()) return;
    const current = detail;
    const {openImportDialog} = await import('./reconcile_ingest/dialog.mjs?v=5');
    if (!isActive() || detail !== current) return;
    await openImportDialog({
      openDialog, closeDialog, api, serviceFetch, metrics:current?.metrics || metrics,
      owner:getOwner(), ownerReadOnly:isOwnerLocked(), esc, toast, initialKind,
      async getRound(records, owner) {
        const [start, end] = importMonths(records, selectedMonth);
        if (current && current.start_month <= start && current.end_month >= end) return current;
        return openPeriod(start, end, owner);
      },
      onImported(updated, operator) {
        const existing = new Set(detail?.sources.map(source => source.id));
        const newSources = updated.sources.filter(source => !existing.has(source.id));
        detail = updated;
        rememberOwner(operator);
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

  host.addEventListener('click', async event => {
    const button = event.target.closest('button[data-rec]');
    if (!button || !isActive()) return;
    const {rec, id} = button.dataset;
    try {
      if (rec === 'retry') await load();
      else if (rec === 'metrics') editMetrics();
      else if (rec === 'baseline') changeBaseline();
      else if (rec === 'import') await addSource(id);
      else if (rec === 'source') await sourceDialog(id);
      else if (rec === 'source-pending') openSourceRecords(id, 'pending');
      else if (rec === 'record') recordDialog(detail.records.find(record => record.id === id));
      else if (rec === 'issue') issueDialog(id);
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
      } else if (rec === 'view' || rec === 'result-filter') {
        if (rec === 'view') {
          if (id === 'records') {
            status = 'pending';
            sourceFilter = '';
          }
          view = id;
        }
        else resultFilter = id;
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
  });

  host.addEventListener('change', async event => {
    if (!isActive()) return;
    const {recChange, recSelect} = event.target.dataset;
    if (recSelect) {
      if (event.target.checked) selectedRecords.add(recSelect);
      else selectedRecords.delete(recSelect);
      showSelection();
    } else if (recChange) {
      clearSelection();
      if (recChange === 'round' || recChange === 'month') {
        if (recChange === 'month') {
          if (!event.target.value) { event.target.value = selectedMonth; return; }
          selectedMonth = event.target.value;
          selectedRound = '';
        } else selectedRound = event.target.value;
        view = 'sources';
        sourceFilter = '';
        resultTarget = '';
        resultFilter = 'locks';
        await load();
      } else {
        if (recChange === 'status') status = event.target.value;
        else if (recChange === 'result-target') resultTarget = event.target.value;
        else sourceFilter = event.target.value;
        render();
        host.querySelector('[data-rec-change="' + recChange + '"]')?.focus();
      }
    }
  });

  return {load};
}
