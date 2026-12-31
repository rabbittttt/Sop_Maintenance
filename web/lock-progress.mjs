export const difficultyLabel = '计划量达成';
const numbers = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2});
const number = value => value == null ? '—' : numbers.format(value);
const percent = value => value == null ? '—' : (value * 100).toFixed(1) + '%';
const range = values => values?.length ? [...new Set(values)].map(number).join(' – ') : '—';
const methodNames = {
  recent_7:'近 7 天日均', recent_28:'近 28 天日均', weekday:'星期结构', month_progress:'历史月内进度',
};

function gapText(row) {
  if (row.gap == null) return '—';
  const final = row.remaining_days === 0;
  if (row.gap > 0) return (final ? '最终差 ' : '还差 ') + number(row.gap);
  if (row.gap < 0) return (final ? '最终超出 ' : '超出 ') + number(-row.gap);
  return row.plan === 0 ? '差额 0' : '已达标';
}

function difficulty(row) {
  if (row.plan == null) return row.plan_reason;
  if (!row.plan) return '计划为 0';
  if (row.locked == null) return row.reason;
  if (row.remaining_days === 0) return row.gap > 0 ? '月末未达标' : '月末已达标';
  if (row.required_daily === 0) return '已达标';
  if (!row.required_daily) return row.reason;
  const recent = row.avg7 ?? row.avg28;
  if (recent == null) return '近期日量不完整';
  const period = row.avg7 == null ? '28' : '7';
  if (recent === 0) return '近 ' + period + ' 天无锁单';
  if (row.required_daily <= recent) return '按近 ' + period + ' 天节奏可达';
  return '较近 ' + period + ' 天需提速 ' + percent(row.required_daily / recent - 1);
}

export function difficultySummary(row, {showLag = true} = {}) {
  let text = difficulty(row);
  if (row.plan > 0 && row.gap != null && (!row.remaining_days || row.gap <= 0)) text = gapText(row);
  else if (row.required_daily > 0) text = '需 ' + number(row.required_daily) + ' 台/天 · ' + text;
  return (text || '数据不足') + (showLag && row.lag_days > 0 ? ' · 滞后 ' + row.lag_days + ' 天' : '');
}

export function lockDate(row) {
  return row.cutoff ? '完整至 ' + row.cutoff : row.latest ? '最新日量 ' + row.latest : '';
}

export function lockFileTime(row) {
  return row?.lock_file_updated_at ? '锁单源文件更新于 ' + row.lock_file_updated_at.slice(0, 16).replace('T', ' ') : '';
}

export function planVersion(row) {
  if (row.plan_source === 'committee') {
    const info = [row.plan_committee_label, row.plan_as_of && '决议日 ' + row.plan_as_of,
      row.plan_decision_id && '结论 #' + row.plan_decision_id].filter(Boolean).join(' · ');
    return info ? '计委决策（' + info + '）' : '计委决策 SOP 计划量';
  }
  if (row.plan_cutoff) return '计划冻结时点 ' + row.plan_cutoff;
  if (row.plan == null || !Object.hasOwn(row, 'plan_as_of')) return '';
  return (row.before_receipt ? '入库修正前最后一版' : '取数时的 SOP 计划量') +
    (row.plan_as_of ? ' · 版本日期 ' + row.plan_as_of : ' · 版本日期未留存');
}

// Both views use the complete-day figures frozen with the batch. The monthly
// reconciliation cells can have a different cutoff or a different plan.
export const difficultyMetrics = [
  {key:'locked', label:'累计交车锁单', unit:'台'},
  {key:'attainment', label:'达成率', format:row => percent(row.attainment)},
  {key:'gap', label:'计划差额', unit:'台', format:row => row.gap === 0 ? '0' : gapText(row)},
  {key:'remaining_days', label:'剩余天数', unit:'天'},
  {key:'required_daily', label:'剩余日均所需', unit:'台/天'},
  {key:'avg7', label:'近 7 天日均', unit:'台/天'},
  {key:'avg28', label:'近 28 天日均', unit:'台/天'},
  {key:'projection', label:'月底锁单区间', unit:'台', format:row => range(row.projection)},
];

export function difficultyValue(row, metric) {
  const value = row?.[metric.key];
  if (value == null || (Array.isArray(value) && !value.length)) return null;
  return metric.format ? metric.format(row) : number(value);
}

function windowDates(end, length) {
  const start = new Date(end + 'T00:00:00Z');
  if (!Number.isFinite(start.getTime())) return '';
  start.setUTCDate(start.getUTCDate() - length + 1);
  return start.toISOString().slice(0,10) + ' 至 ' + end;
}

export function difficultyDialog(row, period, esc, captured) {
  const date = lockDate(row) || '暂无完整日量';
  const metrics = [[row.plan_cutoff ? '冻结 SOP 计划量（台）' : 'SOP 计划量（台）', number(row.plan)]];
  for (const metric of difficultyMetrics) {
    const missing = metric.key === 'avg7' || metric.key === 'avg28' ? '连续日量不足' : '—';
    const days = metric.key === 'avg7' ? 7 : metric.key === 'avg28' ? 28 : 0;
    const end = row.pace_end || row.cutoff;
    metrics.push([metric.label + (metric.unit ? '（' + metric.unit + '）' : ''), difficultyValue(row, metric) ?? missing,
      days && end && row[metric.key] != null ? windowDates(end, days) : '']);
  }
  return '<section class="rec-progress-detail"><h2>' + esc(row.label) + ' · ' + difficultyLabel + '</h2><p>' +
    esc([period, captured, planVersion(row), row.lock_source, date, lockFileTime(row), '需求侧锁单'].filter(Boolean).join(' · ')) +
    '</p><strong>' + esc(difficultySummary(row)) + '</strong>' +
    '<ul class="rec-detail-list">' + metrics.map(([label,value,range]) => '<li><span>' + label +
      (range ? '<small>' + esc(range) + '</small>' : '') + '</span><strong>' +
      esc(value) + '</strong></li>').join('') + '</ul>' +
    (row.reason && !difficultySummary(row).includes(row.reason) ? '<p>' + esc(row.reason) + '</p>' : '') +
    (row.history ? historyDetail(row, esc) : '') + '</section>';
}

function historyDetail(row, esc) {
  const h = row.history;
  if (!h.samples) return '<h3>历史验证</h3><p>暂无可比月份 · ' + esc(h.reason) + '</p>';
  const sample = (stats, kind) => {
    const n = stats[kind + '_samples'];
    return n ? number(stats[kind + '_mae']) + ' / ' + n + ' 月' : '—';
  };
  const checks = result => result?.samples ? result.correct + ' / ' + result.samples : '—';
  const rows = Object.entries(methodNames).map(([key, name]) => {
    const stats = h.methods[key];
    const forecast = stats.remaining == null ? '—' : number(row.locked + stats.remaining);
    return '<tr><th scope="row">' + name + '</th><td>' + forecast + '</td><td>' + sample(stats, 'archived') +
      '</td><td>' + sample(stats, 'replay') + '</td><td>' + checks(stats.plan_checks.archive) +
      '</td><td>' + checks(stats.plan_checks.replay) + '</td></tr>';
  }).join('');
  const holdout = h.holdout;
  const quality = holdout.brier == null ? '' : '<p>留出 ' + holdout.samples + ' 月 · 概率评分 ' + number(holdout.brier) +
    ' · 基准 ' + number(holdout.baseline_brier) + ' · 校准误差 ' + percent(holdout.calibration_error) + '</p>';
  const statement = h.probability == null ? esc(h.reason) :
    '达标概率 ' + percent(h.probability) + ' · 留出样本 ' + h.probability_samples + ' 个月';
  return '<h3>历史验证</h3>' +
    '<p>距月末 ' + row.remaining_days + ' 天 · 历史剩余锁单 ' +
    range(h.remaining_range) + ' 台（' + h.samples + ' 个月）</p>' +
    '<p>真实留档 ' + h.archived_samples + ' 个月 · 事后回放 ' + (h.samples - h.archived_samples) +
    ' 个月 · 有当时计划 ' + h.plan_samples + ' 个月</p>' +
    '<div class="table-scroll" tabindex="0" aria-label="同期锁单量验证"><table class="rec-table"><thead><tr>' +
    '<th>方法</th><th>预计月底量</th><th>留档误差 / 样本</th><th>回放误差 / 样本</th><th>留档判对 / 有计划</th><th>回放判对 / 有计划</th>' +
    '</tr></thead><tbody>' + rows + '</tbody></table></div><p>月底量与平均绝对误差单位均为台</p>' +
    '<p>' + statement + '</p>' + quality;
}
