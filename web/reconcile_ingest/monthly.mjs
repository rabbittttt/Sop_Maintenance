const monthPattern = /^(?:19|20|21)\d{2}-(?:0[1-9]|1[0-2])$/;
const datePattern = /^((?:19|20|21)\d{2}-(?:0[1-9]|1[0-2]))-(?:0[1-9]|[12]\d|3[01])$/;
const actualMetrics = {supply_plan:'supply_actual', supply_actual:'supply_actual',
  inbound_forecast:'inbound_actual', inbound_actual:'inbound_actual'};
const planMetrics = {supply_plan:'supply_plan', supply_actual:'supply_plan',
  inbound_forecast:'sop_plan', inbound_actual:'sop_plan'};
const withdrawnMetrics = new Set(['opening_stock', 'adjustments', 'transit', 'retired_stock']);

export function historicalFlow(record, currentDate) {
  if (!Object.hasOwn(actualMetrics, record.metric)) return false;
  if (record.granularity === 'day' && validDay(record.period)) return record.period < currentDate;
  return record.granularity === 'month' && monthPattern.test(record.period) && record.period < currentDate.slice(0, 7);
}

function validDay(value) {
  if (!datePattern.test(value)) return false;
  const parsed = new Date(value + 'T00:00:00Z');
  return !Number.isNaN(+parsed) && parsed.toISOString().startsWith(value);
}

function scopeKey(record, month) {
  return JSON.stringify([month, record.model, record.variant, record.metric, record.original_metric || '', record.location, record.batch, record.scope,
    record.model && record.metric ? '' : record.source_ref, record.warnings.includes('旧版已排除')]);
}

// Finalize each source independently: overlapping evidence from other sources
// is still reconciled by the existing source-conflict rules.
export function monthlyRecords(records, currentDate, decision, restore = false) {
  const groups = new Map(), reported = new Map(), results = [];
  for (const input of records) {
    // The original attachment or message is retained even when all its metrics are retired.
    if (withdrawnMetrics.has(input.metric)) {
      // An old backup may only contain the row as evidence; the service preserves
      // these original records with excluded status.
      if (restore && input.metric !== 'retired_stock') results.push(input);
      continue;
    }
    let metric = input.metric;
    if (historicalFlow(input, currentDate) && decision) metric = (decision === 'confirmed' ? actualMetrics : planMetrics)[metric];
    else if (metric === 'inbound_forecast') metric = 'sop_plan';
    else if (metric === 'closing_stock') metric = 'monthly_stock';
    const record = {...input, metric};
    if (input.metric === 'inbound_forecast' || (input.metric === 'inbound_actual' && metric === 'sop_plan')) {
      record.original_metric = input.metric;
    }
    if (record.granularity === 'month' && (monthPattern.test(record.period) || !record.period)) {
      results.push(record);
      const key = scopeKey(record, record.period);
      // More than one reported total remains ambiguous even if one matches the daily evidence.
      reported.set(key, reported.has(key) ? null : record);
      continue;
    }
    if (record.granularity !== 'day' || !validDay(record.period)) {
      results.push({...record, granularity:'month', period:'', quantity:null, warnings:[
        '原期间无法直接归入一个自然月，请核对月度数量。', ...record.warnings].slice(0, 30)});
      continue;
    }
    const month = record.period.slice(0, 7);
    const key = scopeKey(record, month);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(record);
  }
  for (const [key, rows] of groups) {
    const daily = summarizeDays(rows), total = reported.get(key);
    if (total && daily.quantity !== null && total.quantity === daily.quantity) {
      total.original_text = (total.original_text + '\n' + daily.source_ref + '\n' + daily.original_text).slice(0, 10000);
      total.warnings = ['原月数与同来源日明细核对一致。', ...total.warnings].slice(0, 30);
    } else results.push(daily);
  }
  return results;
}

function summarizeDays(rows) {
  rows.sort((a, b) => a.period.localeCompare(b.period) ||
    (a.source_clock || '24:00:00').localeCompare(b.source_clock || '24:00:00'));
  const first = rows[0], last = rows.at(-1), month = first.period.slice(0, 7);
  const days = new Set(rows.map(row => row.period));
  const notes = [...new Set(rows.flatMap(row => row.warnings))];
  let quantity = null;
  if (first.metric === 'monthly_stock') {
    const required = new Date(Date.UTC(+month.slice(0,4), +month.slice(5), 0)).toISOString().slice(0,10);
    const observations = rows.filter(row => row.period === required);
    const observed = observations.at(-1);
    if (last.period !== required) {
      notes.unshift(`缺少 ${required} 的库存观测，最近观测为 ${last.period}（${last.quantity ?? '数量缺失'}）。`);
    } else if (!observed || observed.source_clock === 'invalid' ||
               !Number.isSafeInteger(observed.quantity) || observed.quantity < 0) {
      notes.unshift(required + ' 缺少有效的库存数量或时间，请核对原资料。');
    } else if (observations.some(row => (row.source_clock || '24:00:00') === (observed.source_clock || '24:00:00') &&
        row.quantity !== observed.quantity)) {
      notes.unshift(required + ' 最后时点的库存数量不一致，请核对后填写。');
    } else {
      quantity = observed.quantity;
      notes.unshift('取月末库存观测 ' + required + ' ' + (observed.source_clock || '24:00'));
    }
  } else if (rows.length !== days.size) {
    notes.unshift('同一天的同口径明细重复，请核对来源后填写月合计。');
  } else if (rows.every(row => Number.isSafeInteger(row.quantity))) {
    const sum = rows.reduce((n, row) => n + row.quantity, 0);
    if (Number.isSafeInteger(sum) && Math.abs(sum) <= 10**12) quantity = sum;
    else notes.unshift('日数据合计超出范围，请核对原资料。');
  } else notes.unshift('日明细含缺失数量，请核对后填写月合计。');
  const range = `${first.period} 至 ${last.period}（${days.size} 天）`;
  const evidence = rows.map(row => `${row.period}${row.source_clock ? ' ' + row.source_clock : ''} · ${row.source_ref} · ${row.quantity ?? '缺数'}`).join('\n');
  const original = (evidence + '\n' + first.original_text).slice(0, 10000);
  return {...first, period:month, granularity:'month', quantity, source_start_date:first.period,
    source_ref:(range + ' / ' + first.source_ref + (rows.length > 1 ? ' … ' + last.source_ref : '')).slice(0,500),
    original_text:original, warnings:notes.slice(0, 30)};
}
