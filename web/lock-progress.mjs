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

function renderRow(row, esc) {
  const history = row.history;
  const actualDate = row.cutoff ? '截至 ' + row.cutoff : row.latest ? '最新日量 ' + row.latest : '暂无完整日量';
  const late = row.lag_days > 0 ? ' · 滞后 ' + row.lag_days + ' 天' : '';
  const note = reason => reason ? '<small>' + esc(reason) + '</small>' : '';
  const cell = (label, body, cls='') => '<td class="' + cls + '" data-label="' + label + '">' + body + '</td>';
  const pace = key => row[key] == null ? '—' + note('连续日量不足') : number(row[key]);
  let forecast = range(row.projection);
  if (!row.remaining_days) forecast = '—';
  else if (row.projection.length === 1 && (row.avg7 == null || row.avg28 == null)) {
    forecast += note(row.avg7 == null ? '按近 28 天' : '按近 7 天');
  }
  const status = difficulty(row);
  let validation = '';
  if (history) {
    const evidence = history.probability == null
      ? (row.plan && row.gap > 0 ? note(history.reason) : '')
      : '<strong>达标概率 ' + percent(history.probability) + '</strong>' +
        note('留出 ' + history.probability_samples + ' 个月');
    const past = history.samples ? '历史剩余锁单 ' + range(history.remaining_range) + ' 台 · ' + history.samples + ' 个月' : '历史验证 · 暂无可比月';
    validation = evidence + '<button type="button" class="rec-progress-evidence" data-rec="lock-history" data-id="' +
      esc(row.id) + '" aria-label="' + esc(row.label) + ' 锁单历史验证">' + past + '</button>';
  }
  return '<tr><th scope="row">' + esc(row.label) + note(actualDate + late) + '</th>' +
    cell('剩余日均所需', number(row.required_daily), 'rec-required') +
    cell('剩余天数', number(row.remaining_days)) +
    cell('计划差额', esc(gapText(row)), row.gap > 0 ? 'rec-shortfall' : '') +
    cell('累计交车锁单', number(row.locked)) +
    cell('SOP 计划', number(row.plan)) +
    cell('达成率', percent(row.attainment)) +
    cell('近 7 天日均', pace('avg7')) + cell('近 28 天日均', pace('avg28')) +
    cell('月底锁单区间', forecast) +
    cell('达标难度', esc(status) + note(row.reason !== status ? row.reason : '') + validation, 'rec-progress-status') + '</tr>';
}

export function progressView(report, error, target, {esc, option, emptyState, action}) {
  if (error) return {content:emptyState(error, action('retry-progress','重新读取'))};
  if (!report) return {content:'<div class="loading-state" role="status">正在读取月末锁单</div>'};
  const months = report.months.map((month, index) =>
    option(month, month + (index ? ' 上月月末' : ' 本月'), report.month)).join('');
  const models = report.rows.map(row => option(row.id, row.label, target)).join('');
  const filters = '<label class="field inline-field">锁单月份<select data-rec-change="lock-month">' + months + '</select></label>' +
    '<label class="field inline-field">车型<select data-rec-change="lock-target">' + option('', '全部车型', target) + models + '</select></label>';
  const rows = report.rows.filter(row => !target || row.id === target);
  const titles = ['车型 / 完整截至日','剩余日均所需','剩余天数','计划差额','累计交车锁单','SOP 计划','达成率',
    '近 7 天日均','近 28 天日均','月底锁单区间','达标难度'];
  const content = rows.length ? '<div class="table-scroll" tabindex="0" aria-label="月末锁单进度与达标难度">' +
    '<table class="rec-table rec-progress"><thead><tr>' + titles.map(label => '<th scope="col">' + label + '</th>').join('') +
    '</tr></thead><tbody>' + rows.map(row => renderRow(row, esc)).join('') + '</tbody></table></div>' : emptyState('该月暂无可对照车型');
  const meta = (report.month === report.months[0] ? '当前 SOP' : '月末计划回放') +
    ' · 最晚计至 ' + report.through + ' · 需求侧锁单（台）';
  return {filters, content, meta:esc(meta)};
}

export function historyDialog(row, esc) {
  const h = row.history;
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
  return '<section class="rec-progress-detail"><h2>' + esc(row.label) + ' · 月末锁单验证</h2>' +
    '<p>截至 ' + row.cutoff + ' · 距月末 ' + row.remaining_days + ' 天 · 历史剩余锁单 ' +
    range(h.remaining_range) + ' 台（' + h.samples + ' 个月）</p>' +
    '<p>真实留档 ' + h.archived_samples + ' 个月 · 事后回放 ' + (h.samples - h.archived_samples) +
    ' 个月 · 有当时计划 ' + h.plan_samples + ' 个月</p>' +
    '<div class="table-scroll" tabindex="0" aria-label="同期锁单量验证"><table class="rec-table"><thead><tr>' +
    '<th>方法</th><th>预计月底量</th><th>留档误差 / 样本</th><th>回放误差 / 样本</th><th>留档判对 / 有计划</th><th>回放判对 / 有计划</th>' +
    '</tr></thead><tbody>' + rows + '</tbody></table></div><p>月底量与平均绝对误差单位均为台</p>' +
    '<p>' + statement + '</p>' + quality + '</section>';
}
