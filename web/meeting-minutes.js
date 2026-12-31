// 计委会纪要工作台：
// - 二级/三级（二级授权）Word：纯黑白正式公文；三级仅分品牌且含选配比例，二级鸿蒙智行全盘且含所有车型合计。
// - 一级 PPT：16:9 华为风格纯白红灰蓝胶片；先分车型（周度锁单趋势双轴组合图 + S&OP表），再分品牌汇总。
const minutesHostKey = 'sop-minutes-host';
const minutesLocationKey = 'sop-minutes-location';
const minutesReviewerKey = 'sop-minutes-reviewer';
const minutesReportToKey = 'sop-minutes-report-to';
const minutesMainToKey = 'sop-minutes-main-to';
const minutesCcToKey = 'sop-minutes-cc-to';
const minutesPresetKey = 'sop-minutes-preset';

const minutesPresets = {
  'l1-ppt': { mode: 'ppt', level: 1, label: '一级计委 · PPT' },
  'l2-word': { mode: 'word', level: 2, label: '二级计委 · Word' },
  'l3-word': { mode: 'word', level: 3, label: '三级/二级授权 · Word' },
};

const MINUTES_DIM_ORDER = ['版本', '动力', '电池包', '外观', '内饰', '轮毂'];
const MINUTES_MIX_PALETTE = ['#FFF2CC', '#E2F0D9', '#C8E8E8', '#A8D8EA', '#A0C1E8', '#DCC5ED', '#F0C8C8', '#F8D8B0'];
const minutesTrendCache = new Map();

function minutesPresetForLevel(level) {
  const num = Number(level);
  if (num === 1) return 'l1-ppt';
  if (num === 3) return 'l3-word';
  return 'l2-word';
}

function minutesCnNum(n) {
  const num = Math.floor(Number(n) || 0);
  if (num <= 0) return '零';
  const chars = '零一二三四五六七八九';
  if (num < 10) return chars[num];
  if (num === 10) return '十';
  if (num < 20) return '十' + chars[num % 10];
  if (num < 100) {
    const t = Math.floor(num / 10);
    const o = num % 10;
    return chars[t] + '十' + (o ? chars[o] : '');
  }
  return String(num);
}

function minutesCnDate(isoDate) {
  const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(String(isoDate || '').trim());
  if (!m) return '';
  const digits = '〇一二三四五六七八九';
  const y = m[1].split('').map(ch => digits[Number(ch)]).join('');
  return `${y}年${minutesCnNum(Number(m[2]))}月${minutesCnNum(Number(m[3]))}日`;
}

function minutesDefaultTime(isoDate) {
  const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(String(isoDate || '').trim());
  return m ? `${Number(m[1])}/${Number(m[2])}/${Number(m[3])}` : String(isoDate || '');
}

function minutesSigned(value) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value === 0) return '0';
  return (value > 0 ? '+' : '') + fmt(value);
}

function minutesFmtWanShort(value) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (Math.abs(value) >= 10000) return `${(value / 10000).toFixed(2).replace(/\.?0+$/, '')}万`;
  return Math.abs(value) >= 1000 ? `${(value / 10000).toFixed(2)}万` : fmt(value);
}

function minutesFmtWanOrTai(value) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (Math.abs(value) >= 10000) {
    const wan = (value / 10000).toFixed(2).replace(/\.?0+$/, '');
    return `${wan}万台`;
  }
  return `${fmt(value)}台`;
}

function minutesPct(delta, base) {
  if (delta == null || base == null || base === 0) return null;
  const value = (delta * 100) / base;
  return `${value > 0 ? '+' : ''}${value.toFixed(1)}%`;
}

function minutesBaseShort(label) {
  const txt = String(label || '上期').trim();
  return txt.startsWith('上期') ? '上期' : txt.slice(0, 8);
}

function minutesMonthLabel(month) {
  return /^\d{4}-\d{2}$/.test(month || '') ? `${month.slice(0, 4)}.${month.slice(5)}` : String(month || '');
}

function minutesMonthShortCn(month) {
  return /^\d{4}-\d{2}$/.test(month || '') ? `${Number(month.slice(5, 7))}月` : String(month || '');
}

function minutesSplitYearBlocks(list) {
  if (!list?.length) return [];
  const raw = [];
  for (const mo of list) {
    const yr = /^\d{4}-\d{2}$/.test(mo || '') ? mo.slice(0, 4) : '';
    if (!raw.length || raw.at(-1).year !== yr) raw.push({ year: yr, months: [mo] });
    else raw.at(-1).months.push(mo);
  }
  const multi = raw.length > 1;
  return raw.map((g, idx) => {
    const yy = g.year.length === 4 ? g.year.slice(2) : '';
    if (!g.year) {
      return { year: '', months: g.months, headers: g.months.map(String), totalLabel: '合计', baseLabel: '上期', deltaLabel: '变化' };
    }
    const m1 = Number(g.months[0].slice(5, 7));
    const m2 = Number(g.months.at(-1).slice(5, 7));
    const isFull = g.months.length === 12 || idx === 0;
    const rng = m1 !== m2 ? `${m1}-${m2}月` : `${m1}月`;
    return {
      year: g.year,
      months: g.months,
      headers: g.months.map((m, j) => (multi && idx > 0 && j === 0 ? `${yy}年${Number(m.slice(5, 7))}月` : `${Number(m.slice(5, 7))}月`)),
      totalLabel: isFull ? `${yy}年合计` : `${rng}合计`,
      baseLabel: isFull ? `${yy}年上期` : `${rng}上期`,
      deltaLabel: isFull ? `${yy}年变化` : '变化',
    };
  });
}

function minutesSumBlock(mapObj, ms) {
  return minutesSumKnown(ms.map(m => mapObj?.[m]));
}

function minutesShortMonthHeaders(list) {
  const years = new Set(list.filter(m => /^\d{4}-\d{2}$/.test(m || '')).map(m => m.slice(0, 4)));
  const multi = years.size > 1;
  let prev = null;
  return list.map(m => {
    if (!/^\d{4}-\d{2}$/.test(m || '')) return String(m || '');
    const yr = m.slice(0, 4);
    const mo = Number(m.slice(5, 7));
    const label = multi && (prev === null || yr !== prev) ? `${yr.slice(2)}年${mo}月` : `${mo}月`;
    prev = yr;
    return label;
  });
}

function minutesMonthRangeShort(list) {
  if (!list.length) return '';
  if (list.length === 1) {
    const m = list[0];
    return /^\d{4}-\d{2}$/.test(m || '') ? `${m.slice(2, 4)}年${Number(m.slice(5, 7))}月` : String(m || '');
  }
  const a = list[0];
  const b = list.at(-1);
  if (/^\d{4}-\d{2}$/.test(a || '') && /^\d{4}-\d{2}$/.test(b || '')) {
    if (a.slice(0, 4) === b.slice(0, 4)) return `${a.slice(2, 4)}年${Number(a.slice(5, 7))}-${Number(b.slice(5, 7))}月`;
    return `${a.slice(2, 4)}年${Number(a.slice(5, 7))}月-${b.slice(2, 4)}年${Number(b.slice(5, 7))}月`;
  }
  return `${a}-${b}`;
}

function minutesMonthRangeText(list) {
  if (!list.length) return '无';
  return list.length === 1
    ? minutesMonthLabel(list[0])
    : `${minutesMonthLabel(list[0])}—${minutesMonthLabel(list.at(-1))}（${list.length}个月）`;
}

function minutesDocTitleLines(model) {
  const level = Number(model.level);
  const custom = String(model.title || '').trim();
  const pm = /^(\d{4})-(\d{1,2})/.exec(model.period || '');
  const periodCn = pm ? `${pm[1].slice(2)}年${Number(pm[2])}月` : (model.period || '');
  const noCn = minutesCnNum(model.meetingNo || 1);
  let line1 = '智选车二级计委会会议';
  let defaultL2 = `鸿蒙智行${periodCn}第${noCn}次会议纪要`;
  if (level === 3) {
    line1 = '智选车二级计委计划授权会议';
    const bp = model.brandRows?.length === 1 ? model.brandRows[0].brand : (model.scopeLabel || '');
    defaultL2 = `${bp}项目${periodCn}第${noCn}次会议纪要`;
  }
  if (custom) {
    const parts = custom.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    return parts.length >= 2 ? [parts[0], parts[1]] : [line1, parts[0]];
  }
  return [line1, defaultL2];
}

function minutesLevelName(level, brandName = '') {
  const num = Number(level);
  if (num === 0) return 'SOP周例会';
  return committeeLevelLabel(num, brandName);
}

function minutesParseActions(text) {
  return String(text || '')
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .map(line => {
      const parts = line.split(/[|｜\t]/).map(item => item.trim());
      return {
        task: parts[0] || line,
        owner: parts[1] || '',
        due: parts[2] || '',
      };
    });
}

function minutesParseLines(text) {
  return String(text || '')
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean);
}

function minutesSumKnown(values) {
  let sum = 0;
  let count = 0;
  for (const v of values) {
    if (v != null && Number.isFinite(v)) {
      sum += v;
      count++;
    }
  }
  return count ? sum : null;
}

function minutesCommitteeValue(level, modelKey, month) {
  const rec = committeeIndex.get(committeeKey(level, modelKey, month));
  return rec?.sop ?? null;
}

function minutesScopeLabel(brandScope, brandList, level = 2) {
  if (Number(level) === 2) return '鸿蒙智行';
  if (brandScope && brandScope.startsWith('brand:')) return brandScope.slice(6);
  if (brandScope === 'all') return '全部品牌';
  if (brandList.length === 1) return brandList[0];
  if (brand) return brand;
  const suffix = excludedBrandNote(showWenjie, showShangjie);
  return showWenjie && showShangjie ? '鸿蒙智行' : `当前筛选${suffix}`;
}

function minutesBrandFilter(brandScope, ps, level = 2) {
  if (Number(level) === 2 || brandScope === 'all') {
    return products({ applyFilters: false, includeWenjie: true, includeShangjie: true });
  }
  if (brandScope && brandScope.startsWith('brand:')) {
    const targetBrand = brandScope.slice(6);
    return products({ applyFilters: false, includeWenjie: true, includeShangjie: true })
      .filter(p => p.brand === targetBrand);
  }
  return ps.filter(p => !rowHidden('brand', p.brand) && !rowHidden('model', modelGroupKey(p)));
}

function minutesResolveMonths(preset) {
  const available = new Set(planMonths());
  const current = state?.current_month || '';
  if (preset === 'next_3') {
    const list = [0, 1, 2].map(i => shift(current, i)).filter(m => !state?.plan_end || m <= state.plan_end);
    return list.filter(m => available.has(m)).length ? list.filter(m => available.has(m)) : list;
  }
  if (preset === 'visible') return months();
  if (typeof preset === 'string' && preset.startsWith('year:')) return yearMonths(preset.slice(5));
  const list = Array.from({ length: 7 }, (_, i) => shift(current, i)).filter(m => !state?.plan_end || m <= state.plan_end);
  return list.filter(m => available.has(m)).length ? list.filter(m => available.has(m)) : list;
}

function minutesBaselineLabel(baseline) {
  if (baseline === 'draft_baseline') return '保存前计划';
  if (baseline === 'current_sop') return '当前最新SOP';
  if (typeof baseline === 'string' && baseline.startsWith('committee:')) {
    const lvl = Number(baseline.slice(10));
    return `上期${committeeLevels[lvl] || '计委'}`;
  }
  return '';
}

function minutesNormKey(name) {
  return String(name || '').normalize('NFKC').replace(/\s+/g, '').replace(/(总计|汇总|合计)$/, '').toLowerCase();
}

function minutesLatestStockFor(brandName, modelName, ps) {
  const metrics = (state?.plan_metrics || []).filter(r => r.metric === 'monthly_stock');
  if (!metrics.length) return null;
  const targets = new Set([JSON.stringify([minutesNormKey(brandName), minutesNormKey(modelName)])]);
  if (Array.isArray(ps)) {
    for (const p of ps) targets.add(JSON.stringify([minutesNormKey(p.brand), minutesNormKey(p.model)]));
    if (ps.some(p => p.summary_generation) && typeof childProducts === 'function') {
      for (const child of childProducts(ps)) {
        targets.add(JSON.stringify([minutesNormKey(child.brand), minutesNormKey(child.model)]));
      }
    }
  }
  const byMonth = new Map();
  for (const row of metrics) {
    if (!targets.has(JSON.stringify([minutesNormKey(row.brand), minutesNormKey(row.model)]))) continue;
    if (row.quantity == null || !Number.isFinite(Number(row.quantity))) continue;
    byMonth.set(row.month, (byMonth.get(row.month) || 0) + Number(row.quantity));
  }
  if (!byMonth.size) return null;
  const latestMonth = [...byMonth.keys()].sort().at(-1);
  return { month: latestMonth, value: Math.round(byMonth.get(latestMonth)) };
}

function minutesResolveOptionMixFor(brandName, modelName, mp) {
  if (typeof optionMix === 'undefined' || !optionMix?.rows?.length || typeof optionSourceIndex !== 'function') {
    return [];
  }
  try {
    const sourceFor = optionSourceIndex();
    const generation = optionGeneration({ brand: brandName, model: modelName, products: mp }, sourceFor);
    const entry = generation ? sourceFor(generation) : null;
    if (!entry?.groups?.size) return [];
    const dimNames = [...entry.groups.keys()].sort((a, b) => {
      const ia = MINUTES_DIM_ORDER.indexOf(a);
      const ib = MINUTES_DIM_ORDER.indexOf(b);
      if (ia !== -1 || ib !== -1) return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib);
      return a.localeCompare(b, 'zh-CN');
    });
    return dimNames.map(dim => {
      const rows = entry.groups.get(dim) || [];
      return {
        dimension: dim,
        items: rows
          .filter(r => r && r.option)
          .map(r => ({
            option: String(r.option),
            share: typeof r.share === 'number' && Number.isFinite(r.share) ? r.share : null,
            shareText: (typeof optionShareDisplay === 'function' ? optionShareDisplay(r) : '') || (r.share != null ? `${(r.share * 100).toFixed(2)}%` : '—'),
          })),
      };
    }).filter(d => d.items.length > 0);
  } catch {
    return [];
  }
}

function minutesOptionMixBasisLabel() {
  if (typeof optionMix === 'undefined' || !optionMix) return '';
  const lbl = optionMix.basis_label || '近28天';
  const latest = optionMix.latest_date || '';
  return latest ? `${lbl}，截至 ${latest}` : lbl;
}

function minutesModelTrendQuery(brandName, modelName, mp) {
  const summary = mp.find(p => p.summary_generation)?.summary_generation || '';
  const children = summary && typeof childProducts === 'function' ? childProducts(mp) : [];
  const members = [...new Set(children.flatMap(p => (typeof productGenerations === 'function' ? productGenerations(p) : (p.generation ? [p.generation] : []))))];
  const gens = [...new Set(mp.flatMap(p => (typeof productGenerations === 'function' ? productGenerations(p) : (p.generation ? [p.generation] : []))))];
  const primary = summary || (gens.length ? gens[0] : `${brandName} ${modelName}`);
  const key = JSON.stringify([primary, members]);
  return { key, primary, members };
}

function minutesFormatWeekLabel(period) {
  const m = /^(?:\d{2}|\d{4})-?W(?:K)?(\d{1,2})$/i.exec(String(period || '').trim());
  return m ? `WK${m[1].padStart(2, '0')}` : String(period || '');
}

function minutesExtractWeeklyLockTrend(raw, modelName, periodMonths) {
  if (!raw || typeof raw !== 'object') return { weeklyLockTrend: null, stageMilestones: [] };
  const weekBlock = raw.locks?.week;
  let weeklyLockTrend = null;
  if (weekBlock?.periods?.length) {
    const start = Math.max(0, weekBlock.periods.length - 24);
    const periods = weekBlock.periods.slice(start).map(minutesFormatWeekLabel);
    const totals = (weekBlock.totals || []).slice(start).map(v => Number(v) || 0);
    const byDim = weekBlock.by_dimension || {};
    const dimChoice = raw.locks_default_dimension && byDim[raw.locks_default_dimension]
      ? raw.locks_default_dimension
      : (byDim['动力'] ? '动力' : (byDim['版本'] ? '版本' : Object.keys(byDim)[0]));
    const rawSeries = dimChoice ? (byDim[dimChoice] || []) : [];
    const series = rawSeries.slice(0, 8).map(s => ({
      name: String(s.name || ''),
      values: (s.values || []).slice(start).map(v => Math.max(0, Number(v) || 0)),
    })).filter(s => s.name && s.values.some(v => v > 0));
    weeklyLockTrend = {
      title: `${modelName}周度锁单趋势`,
      periods,
      totals,
      series,
    };
  }
  const monthSet = new Set(periodMonths || []);
  const seen = new Set();
  const stageMilestones = [];
  for (const ann of raw.stage_annotations || []) {
    const mo = String(ann.date || '').slice(0, 7);
    const rawText = String(ann.text || '').trim();
    if (!mo || !monthSet.has(mo) || !rawText) continue;
    const dedup = `${mo}|${rawText}`;
    if (seen.has(dedup)) continue;
    seen.add(dedup);
    const shortLbl = rawText.length > 14 ? rawText.slice(-10) : rawText;
    const dayPart = /^\d{4}-(\d{2})-(\d{2})/.exec(ann.date || '');
    const datePrefix = dayPart ? `${Number(dayPart[1])}/${Number(dayPart[2])}\n` : '';
    stageMilestones.push({ month: mo, label: `${datePrefix}${shortLbl}` });
    if (stageMilestones.length >= 2) break;
  }
  return { weeklyLockTrend, stageMilestones };
}

function minutesFetchModelTrend(brandName, modelName, mp) {
  const { key, primary, members } = minutesModelTrendQuery(brandName, modelName, mp);
  if (minutesTrendCache.has(key)) return minutesTrendCache.get(key);
  const qs = new URLSearchParams({ generation: primary });
  if (members.length) qs.set('members', members.join(','));
  const entry = { status: 'loading', data: null, promise: null };
  entry.promise = api('/api/order-trend?' + qs.toString())
    .then(res => {
      entry.status = 'done';
      entry.data = res && typeof res === 'object' ? res : null;
      return entry.data;
    })
    .catch(() => {
      entry.status = 'error';
      entry.data = null;
      return null;
    });
  minutesTrendCache.set(key, entry);
  return entry;
}

function minutesEnsureTrendDataForModel(model, onReady) {
  const pending = [];
  for (const b of model.brandRows || []) {
    for (const m of b.models || []) {
      const mp = m._products || [];
      if (!mp.length) continue;
      const entry = minutesFetchModelTrend(m.brand, m.model, mp);
      if (entry.status === 'loading' && entry.promise) pending.push(entry.promise);
    }
  }
  if (!pending.length) return null;
  const all = Promise.allSettled(pending).then(() => {
    if (typeof onReady === 'function') onReady();
  });
  return all;
}

function minutesEnsureOptionMix(onReady) {
  if ((typeof optionMix !== 'undefined' && optionMix) || (typeof optionMixError !== 'undefined' && optionMixError)) {
    return null;
  }
  const reqId = typeof optionRequestId !== 'undefined' ? ++optionRequestId : 0;
  return api('/api/option-mix')
    .then(fresh => {
      if (typeof optionRequestId !== 'undefined' && reqId !== optionRequestId) return;
      if (typeof optionMix !== 'undefined') optionMix = fresh;
      if (typeof onReady === 'function') onReady();
    })
    .catch(err => {
      if (typeof optionRequestId !== 'undefined' && reqId !== optionRequestId) return;
      if (typeof optionMixError !== 'undefined') optionMixError = err.message || '选配数据读取失败';
      if (typeof onReady === 'function') onReady();
    });
}

function minutesFinalizeModel(base) {
  const { brandRows, modelRows, periodMonths, hasBaseline } = base;
  const grandMonths = periodMonths.map(m => minutesSumKnown(brandRows.map(b => b.monthly[m])));
  const grandBaseMonths = periodMonths.map(m => minutesSumKnown(brandRows.map(b => b.baseMonthly[m])));
  const grandTotal = minutesSumKnown(brandRows.map(b => b.total));
  const grandBase = minutesSumKnown(brandRows.map(b => b.baseTotal));
  const grandDelta = hasBaseline && grandTotal != null && grandBase != null ? grandTotal - grandBase : null;

  // Build lockOverview from models that have lock data
  let lockOverview = null;
  if (base.mode === 'ppt' && modelRows.some(m => m.recentLock?.value != null)) {
    const monthCounts = new Map();
    for (const m of modelRows) {
      if (m.recentLock?.month) monthCounts.set(m.recentLock.month, (monthCounts.get(m.recentLock.month) || 0) + 1);
    }
    const latestMonth = [...monthCounts.keys()].sort().at(-1) || '';
    if (latestMonth) {
      const items = [];
      let totalLock = 0;
      let hasAny = false;
      for (const m of modelRows) {
        const lockVal = m.lockMonthly?.[latestMonth] ?? (m.recentLock?.month === latestMonth ? m.recentLock.value : null);
        const curPlan = m.monthly?.[state?.current_month] ?? m.monthly?.[periodMonths[0]] ?? null;
        if (lockVal != null) { totalLock += lockVal; hasAny = true; }
        // Build up to 10 recent/covered months for small-multiples mini charts
        const mp = m._products || [];
        const candMonths = [...new Set([
          ...Array.from({ length: 6 }, (_, i) => (state?.current_month ? shift(state.current_month, i - 5) : '')).filter(Boolean),
          ...periodMonths.slice(0, 4),
        ])].sort().slice(-10);
        const draftMap = typeof gridDraft !== 'undefined' && gridDraft ? gridMonthDrafts() : null;
        const rowsT = candMonths.map(mo => {
          const lv = mp.length ? sumSales(mp, mo, salesIndex, true).value : (m.lockMonthly?.[mo] ?? null);
          const pv = m.monthly?.[mo] ?? (mp.length ? displayedSop(mp, mo, true, draftMap?.get(mo) || null).value : null);
          return { mo, lv, pv };
        });
        const firstNonEmpty = rowsT.findIndex(r => r.lv != null || r.pv != null);
        const trimmed = firstNonEmpty >= 0 ? rowsT.slice(firstNonEmpty) : [];
        items.push({
          brand: m.brand,
          model: m.model,
          lock: lockVal,
          currentPlan: curPlan,
          periodTotal: m.total,
          trendMonths: trimmed.map(r => r.mo),
          trendLocks: trimmed.map(r => r.lv),
          trendPlans: trimmed.map(r => r.pv),
        });
      }
      if (hasAny) {
        const monthlyTotals = periodMonths.map((mo, i) => ({ month: mo, total: grandMonths[i] }));
        lockOverview = { latestMonth, totalLock, monthlyTotals, items };
      }
    }
  }

  const meta = state?.meta || {};
  const cutoff = meta.exact_cutoff_date || meta.data_through || meta.latest_month || '';
  const salesThrough = /^\d{4}-\d{2}$/.test(cutoff) ? `${minutesMonthLabel(cutoff)}（月表）` : cutoff || '待确认';
  const generatedAt = state?.now ? dateText(state.now) : new Date().toLocaleString('zh-CN', { hour12: false });

  return {
    ...base,
    grandMonths,
    grandBaseMonths,
    grandTotal,
    grandBase,
    grandDelta,
    lockOverview,
    salesThrough,
    planEndLabel: state?.plan_end ? minutesMonthLabel(state.plan_end) : '',
    generatedAt,
  };
}

function minutesBuildFromPlanning(config) {
  const mode = config.mode === 'word' ? 'word' : 'ppt';
  const level = Number(config.level) || (mode === 'ppt' ? 1 : 2);
  const brandScope = level === 2 ? 'all' : (config.brandScope || 'all');
  const ps = minutesBrandFilter(brandScope, products(), level);
  const periodMonths = minutesResolveMonths(config.monthPreset || 'm6_future');
  const drafts = typeof gridDraft !== 'undefined' && gridDraft ? gridMonthDrafts() : null;
  const baseline = config.baseline || 'none';
  const committeeLevel = baseline.startsWith('committee:') ? Number(baseline.slice(10)) : 0;
  const hasBaseline = baseline === 'draft_baseline' || (committeeLevel >= 1 && committeeLevel <= 3);
  const baselineLabel = minutesBaselineLabel(baseline);

  const orderedBrands = [...new Set([...brands, ...ps.map(p => p.brand)])];
  const brandRows = [];
  const modelRows = [];
  const lockCandidates = [state.current_month, shift(state.current_month, -1), shift(state.current_month, -2)];

  for (const b of orderedBrands) {
    const bp = ps.filter(p => p.brand === b);
    if (!bp.length) continue;
    const bModels = [];
    for (const mName of [...new Set(bp.map(p => p.model))]) {
      const mp = bp.filter(p => p.model === mName);
      const groupKey = `${b}|${mName}`;
      const monthly = {};
      const baseMonthly = {};
      const lockMonthly = {};
      const monthDeltas = [];
      for (const month of periodMonths) {
        const draft = drafts?.get(month) || null;
        const q = displayedSop(mp, month, true, draft);
        const val = q.value;
        monthly[month] = val;
        const lq = sumSales(mp, month, salesIndex, true);
        lockMonthly[month] = lq.value != null ? lq.value : sumSales(mp, month, salesIndex, false).value;

        let baseVal = null;
        if (baseline === 'draft_baseline') {
          baseVal = displayedSop(mp, month, true, null).value;
        } else if (committeeLevel) {
          baseVal = minutesCommitteeValue(committeeLevel, groupKey, month);
        }
        baseMonthly[month] = baseVal;
        if (hasBaseline && val != null && baseVal != null && val !== baseVal) {
          monthDeltas.push({ month, delta: val - baseVal, abs: Math.abs(val - baseVal) });
        }
      }
      const total = minutesSumKnown(periodMonths.map(m => monthly[m]));
      const baseTotal = minutesSumKnown(periodMonths.map(m => baseMonthly[m]));
      const delta = hasBaseline && total != null && baseTotal != null ? total - baseTotal : null;
      const peaks = monthDeltas.sort((a, b2) => b2.abs - a.abs).slice(0, 3);

      let recentLock = null;
      for (const lm of lockCandidates) {
        if (!lm) continue;
        const lq = sumSales(mp, lm, salesIndex, true);
        const lv = lq.value != null ? lq.value : sumSales(mp, lm, salesIndex, false).value;
        if (lv != null) {
          recentLock = { month: lm, value: lv };
          lockMonthly[lm] = lv;
          break;
        }
      }

      const versions = [];
      if (config.includeVersions) {
        const detailProducts = mp.filter(p => !isModelPlan(p) && p.active !== false);
        for (const p of detailProducts) {
          const vMonthly = {};
          const vBaseMonthly = {};
          for (const month of periodMonths) {
            const draft = drafts?.get(month) || null;
            vMonthly[month] = displayedSop([p], month, false, draft).value;
            if (baseline === 'draft_baseline') {
              vBaseMonthly[month] = displayedSop([p], month, false, null).value;
            } else if (committeeLevel) {
              const rec = committeeIndex.get(committeeKey(committeeLevel, groupKey, month));
              vBaseMonthly[month] = rec?.versions?.[p.id] ?? null;
            } else {
              vBaseMonthly[month] = null;
            }
          }
          const vTotal = minutesSumKnown(periodMonths.map(m => vMonthly[m]));
          const vBase = minutesSumKnown(periodMonths.map(m => vBaseMonthly[m]));
          versions.push({
            id: p.id,
            version: p.version,
            monthly: vMonthly,
            baseMonthly: vBaseMonthly,
            total: vTotal,
            baseTotal: vBase,
            delta: hasBaseline && vTotal != null && vBase != null ? vTotal - vBase : null,
          });
        }
      }

      const trendEntry = mode === 'ppt' ? minutesTrendCache.get(minutesModelTrendQuery(b, mName, mp).key) : null;
      const { weeklyLockTrend, stageMilestones } = trendEntry?.data
        ? minutesExtractWeeklyLockTrend(trendEntry.data, mName, periodMonths)
        : { weeklyLockTrend: null, stageMilestones: [] };

      const row = {
        brand: b,
        model: mName,
        label: `${b} ${mName}`,
        isRoot: true,
        monthly,
        baseMonthly,
        lockMonthly,
        total,
        baseTotal,
        delta,
        peaks,
        versions,
        recentLock,
        latestStock: mode === 'ppt' ? minutesLatestStockFor(b, mName, mp) : null,
        optionMix: level === 3 ? minutesResolveOptionMixFor(b, mName, mp) : [],
        weeklyLockTrend,
        stageMilestones,
        _products: mp,
      };
      bModels.push(row);
      modelRows.push(row);
    }

    const monthly = {};
    const baseMonthly = {};
    for (const month of periodMonths) {
      monthly[month] = minutesSumKnown(bModels.map(r => r.monthly[month]));
      baseMonthly[month] = minutesSumKnown(bModels.map(r => r.baseMonthly[month]));
    }
    const total = minutesSumKnown(bModels.map(r => r.total));
    const baseTotal = minutesSumKnown(bModels.map(r => r.baseTotal));
    brandRows.push({
      brand: b,
      models: bModels,
      monthly,
      baseMonthly,
      total,
      baseTotal,
      delta: hasBaseline && total != null && baseTotal != null ? total - baseTotal : null,
    });
  }

  const levelBrand = level === 3 ? (brandRows[0]?.brand || (brandScope.startsWith('brand:') ? brandScope.slice(6) : '')) : '';
  const levelLabel = minutesLevelName(level, levelBrand);
  return minutesFinalizeModel({
    source: 'planning',
    mode,
    level,
    levelLabel,
    title: (config.title || '').trim(),
    period: config.period || state.current_month,
    meetingNo: config.meetingNo || 1,
    meetingDate: config.meetingDate || (state?.now?.slice(0, 10) || ''),
    meetingTime: (config.meetingTime || '').trim(),
    location: (config.location || '').trim(),
    attendees: (config.attendees || '').trim(),
    host: (config.host || '').trim(),
    author: access?.user || owner || '',
    reviewer: (config.reviewer || '').trim(),
    reportTo: (config.reportTo || '').trim(),
    mainTo: (config.mainTo || '').trim(),
    ccTo: (config.ccTo ?? '二级计委成员').trim(),
    scopeLabel: minutesScopeLabel(brandScope, brandRows.map(b => b.brand), level),
    periodMonths,
    brandRows,
    modelRows,
    hasBaseline,
    baselineLabel,
    optionMixBasisLabel: level === 3 ? minutesOptionMixBasisLabel() : '',
    sections: {
      monthlyTable: config.sections?.monthlyTable !== false,
      optionMix: level === 3 && config.sections?.optionMix !== false,
      grandTotal: level === 2 && config.sections?.grandTotal !== false,
      lockOverview: config.sections?.lockOverview !== false,
      modelSlides: config.sections?.modelSlides !== false,
      summarySlides: config.sections?.summarySlides !== false,
      resolutions: config.sections?.resolutions !== false,
      actions: config.sections?.actions !== false,
    },
    includeVersions: Boolean(config.includeVersions),
    resolutions: minutesParseLines(config.resolutionsText),
    actions: minutesParseActions(config.actionsText),
    isDraftPreview: Boolean(drafts && drafts.size),
  });
}

function minutesBuildFromCommittee(config) {
  const detail = config.detail || {};
  const decision = detail.decision || {};
  const level = Number(config.level) || Number(decision.level) || (config.mode === 'ppt' ? 1 : 2);
  const mode = config.mode === 'word' ? 'word' : config.mode === 'ppt' ? 'ppt' : (level === 1 ? 'ppt' : 'word');
  const combined = Boolean(config.combined);
  const calendar = config.calendar || { models: new Map(), months: [], columns: [] };
  const monthsHeld = decision.meeting_date ? decision.meeting_date.slice(0, 7) : decision.period;
  const rawMonths = (calendar.months || []).filter(m => !monthsHeld || m >= monthsHeld);
  const periodMonths = config.monthPreset === 'visible' && calendar.months?.length
    ? [...calendar.months]
    : (rawMonths.length ? rawMonths : [...(calendar.months || [])]);
  const baseline = config.baseline || 'none';
  const hasBaseline = baseline === 'current_sop';
  const baselineLabel = minutesBaselineLabel(baseline);

  const brandFilter = level === 2 ? '' : (config.brandScope && config.brandScope.startsWith('brand:') ? config.brandScope.slice(6) : (level === 3 ? (decision.brand || '') : ''));
  const summaryModels = detail.summary_models || {};
  const allCalModels = calendar.models || new Map();
  const contributions = typeof archiveContributions === 'function'
    ? archiveContributions(allCalModels, summaryModels)
    : new Map();
  const countedByModel = new Map();
  for (const list of contributions.values()) {
    for (const entry of list) countedByModel.set(entry.id, entry.cells);
  }

  const modelMap = new Map();
  const detailProducts = detail.products || [];
  const detailPlans = detail.plans || [];
  const planByProduct = new Map();
  for (const plan of detailPlans) {
    if (!planByProduct.has(plan.product_id)) planByProduct.set(plan.product_id, new Map());
    planByProduct.get(plan.product_id).set(plan.month, plan);
  }
  const allLiveProducts = allProducts();

  for (const [mKey, cells] of allCalModels) {
    const info = committeeModelInfo(mKey);
    if (brandFilter && info.brand !== brandFilter) continue;
    const displayModel = mKey.startsWith('[') && info.parent ? `${info.name.replace(/^.*? · /, '')}` : mKey.split('|')[1] || info.name;
    const monthly = {};
    const countedMonthly = {};
    const baseMonthly = {};
    const countedBaseMonthly = {};
    const lockMonthly = {};
    const monthDeltas = [];

    const liveMatches = allLiveProducts.filter(p => modelGroupKey(p) === mKey);
    const countedCells = countedByModel.has(mKey) ? countedByModel.get(mKey) : cells;
    const hasParentInCal = Boolean(info.parent && summaryModels[info.parent] && allCalModels.has(summaryModels[info.parent]));

    for (const month of periodMonths) {
      const val = cells?.get(month)?.sop ?? null;
      monthly[month] = val;
      const countedVal = countedCells?.get(month)?.sop ?? null;
      countedMonthly[month] = countedVal;
      const baseVal = hasBaseline && liveMatches.length ? displayedSop(liveMatches, month, true).value : null;
      baseMonthly[month] = baseVal;
      countedBaseMonthly[month] = countedVal != null || !hasParentInCal ? baseVal : null;
      lockMonthly[month] = liveMatches.length ? sumSales(liveMatches, month, salesIndex, true).value : null;
      if (hasBaseline && val != null && baseVal != null && val !== baseVal) {
        monthDeltas.push({ month, delta: val - baseVal, abs: Math.abs(val - baseVal) });
      }
    }

    let recentLock = null;
    if (liveMatches.length) {
      for (const lm of [state.current_month, shift(state.current_month, -1), shift(state.current_month, -2)]) {
        if (!lm) continue;
        const lv = sumSales(liveMatches, lm, salesIndex, true).value;
        if (lv != null) { recentLock = { month: lm, value: lv }; lockMonthly[lm] = lv; break; }
      }
    }

    const total = minutesSumKnown(periodMonths.map(m => monthly[m]));
    const baseTotal = minutesSumKnown(periodMonths.map(m => baseMonthly[m]));
    const versions = [];
    if (config.includeVersions) {
      for (const p of detailProducts) {
        if (p.read_only || isModelPlan(p)) continue;
        if (modelGroupKey(p) !== mKey) continue;
        const pPlans = planByProduct.get(p.id);
        const vMonthly = {};
        const vBaseMonthly = {};
        for (const month of periodMonths) {
          vMonthly[month] = pPlans?.get(month)?.sop ?? null;
          vBaseMonthly[month] = null;
        }
        const vTotal = minutesSumKnown(periodMonths.map(m => vMonthly[m]));
        if (vTotal == null) continue;
        versions.push({ id: p.id, version: p.version, monthly: vMonthly, baseMonthly: vBaseMonthly, total: vTotal, baseTotal: null, delta: null });
      }
    }

    const trendEntry = mode === 'ppt' && liveMatches.length ? minutesTrendCache.get(minutesModelTrendQuery(info.brand, displayModel, liveMatches).key) : null;
    const { weeklyLockTrend, stageMilestones } = trendEntry?.data
      ? minutesExtractWeeklyLockTrend(trendEntry.data, displayModel, periodMonths)
      : { weeklyLockTrend: null, stageMilestones: [] };

    if (!modelMap.has(info.brand)) modelMap.set(info.brand, []);
    modelMap.get(info.brand).push({
      brand: info.brand,
      model: displayModel,
      label: info.name,
      isRoot: !hasParentInCal,
      monthly,
      countedMonthly,
      baseMonthly,
      countedBaseMonthly,
      lockMonthly,
      total,
      baseTotal,
      delta: hasBaseline && total != null && baseTotal != null ? total - baseTotal : null,
      peaks: monthDeltas.sort((a, b) => b.abs - a.abs).slice(0, 3),
      versions,
      recentLock,
      latestStock: mode === 'ppt' && liveMatches.length ? minutesLatestStockFor(info.brand, displayModel, liveMatches) : null,
      optionMix: level === 3 && liveMatches.length ? minutesResolveOptionMixFor(info.brand, displayModel, liveMatches) : [],
      weeklyLockTrend,
      stageMilestones,
      _products: liveMatches,
    });
  }

  const brandRows = [];
  const modelRows = [];
  for (const b of [...modelMap.keys()].sort(compareBrands)) {
    const bModels = modelMap.get(b);
    const roots = bModels.filter(m => m.isRoot);
    const monthly = {};
    const baseMonthly = {};
    for (const month of periodMonths) {
      monthly[month] = minutesSumKnown(bModels.map(r => r.countedMonthly[month]));
      baseMonthly[month] = minutesSumKnown(bModels.map(r => r.countedBaseMonthly[month]));
    }
    const total = minutesSumKnown(periodMonths.map(m => monthly[m]));
    const baseTotal = minutesSumKnown(periodMonths.map(m => baseMonthly[m]));
    brandRows.push({
      brand: b,
      models: bModels,
      monthly,
      baseMonthly,
      total,
      baseTotal,
      delta: hasBaseline && total != null && baseTotal != null ? total - baseTotal : null,
    });
    modelRows.push(...(roots.length ? roots : bModels));
  }

  const brandName = level === 3 ? (brandFilter || decision.brand || brandRows[0]?.brand || '') : '';
  return minutesFinalizeModel({
    source: 'committee',
    mode,
    level,
    levelLabel: minutesLevelName(level, brandName),
    title: (config.title || '').trim(),
    period: decision.period || state.current_month,
    meetingNo: decision.meeting_no ?? 1,
    meetingDate: config.meetingDate || decision.meeting_date || '',
    meetingTime: (config.meetingTime || '').trim(),
    location: (config.location || '').trim(),
    attendees: (config.attendees || '').trim(),
    host: (config.host || '').trim(),
    author: access?.user || decision.owner || '',
    reviewer: (config.reviewer || '').trim(),
    reportTo: (config.reportTo || '').trim(),
    mainTo: (config.mainTo || '').trim(),
    ccTo: (config.ccTo ?? '二级计委成员').trim(),
    scopeLabel: level === 2 ? '鸿蒙智行' : (brandFilter || committeeScopeName(decision)),
    periodMonths,
    brandRows,
    modelRows,
    hasBaseline,
    baselineLabel,
    optionMixBasisLabel: level === 3 ? minutesOptionMixBasisLabel() : '',
    sections: {
      monthlyTable: config.sections?.monthlyTable !== false,
      optionMix: level === 3 && config.sections?.optionMix !== false,
      grandTotal: level === 2 && config.sections?.grandTotal !== false,
      lockOverview: config.sections?.lockOverview !== false,
      modelSlides: config.sections?.modelSlides !== false,
      summarySlides: config.sections?.summarySlides !== false,
      resolutions: config.sections?.resolutions !== false,
      actions: config.sections?.actions !== false,
    },
    includeVersions: Boolean(config.includeVersions),
    resolutions: minutesParseLines(config.resolutionsText),
    actions: minutesParseActions(config.actionsText),
    recordId: combined ? '' : `#${decision.id}`,
    isDraftPreview: false,
  });
}

function buildMinutesModel(config = {}) {
  return config.source === 'committee' ? minutesBuildFromCommittee(config) : minutesBuildFromPlanning(config);
}

// ---------------------------------------------------------------------------
// Formal Official-Document Word Preview / Inline HTML / Standalone HTML
// ---------------------------------------------------------------------------

function minutesBuildConclusionSentence(label, periodMonths, total, baseTotal, delta, baselineLabel) {
  const rng = minutesMonthRangeShort(periodMonths);
  const totalTxt = total == null ? '待定' : `${fmt(total)}台`;
  const baseShort = minutesBaseShort(baselineLabel);
  let diffTxt = '';
  if (delta != null && baseTotal != null) {
    if (delta > 0) diffTxt = `，较${baseShort}增加${fmt(delta)}台（${minutesPct(delta, baseTotal)}）`;
    else if (delta < 0) diffTxt = `，较${baseShort}减少${fmt(Math.abs(delta))}台（${minutesPct(delta, baseTotal)}）`;
    else diffTxt = `，较${baseShort}持平`;
  }
  return `经讨论，本期建议${label}（${rng}）预测总量${totalTxt}${diffTxt}。`;
}

function renderOptionMixHtmlTable(optionMix, inline) {
  const verDim = optionMix.find(d => d.dimension === '版本') || null;
  const otherDims = optionMix.filter(d => d.dimension !== '版本');
  const kCols = Math.max(1, verDim ? Math.min(5, verDim.items.length) : 1);
  const tblStyle = 'width:100%;border-collapse:collapse;border:1px solid #000;border-top:1.5px solid #000;border-bottom:1.5px solid #000;background:#fff;font-family:SimSun,"宋体",serif;font-size:12px;color:#000;margin:6px 0 10px;';
  const td = (extra = '') => inline ? `style="border:1px solid #000;padding:5px 4px;text-align:center;vertical-align:middle;background:#fff;color:#000;${extra}"` : (extra ? `style="${extra}"` : '');
  let body = '';
  if (verDim) {
    const chunks = [];
    for (let i = 0; i < verDim.items.length; i += kCols) chunks.push(verDim.items.slice(i, i + kCols));
    const totalRows = chunks.length * 2;
    chunks.forEach((chunk, ci) => {
      const dimCell = ci === 0 ? `<td colspan="2" rowspan="${totalRows}" ${td('font-weight:700;')}>版本</td>` : '';
      const nameCells = Array.from({ length: kCols }, (_, j) => `<td ${td('font-weight:700;')}>${chunk[j] ? esc(chunk[j].option) : ''}</td>`).join('');
      const shareCells = Array.from({ length: kCols }, (_, j) => `<td ${td()}>${chunk[j] ? esc(chunk[j].shareText) : ''}</td>`).join('');
      body += `<tr>${dimCell}${nameCells}</tr><tr>${shareCells}</tr>`;
    });
  }
  for (const dim of otherDims) {
    dim.items.forEach((it, idx) => {
      const dimCell = idx === 0 ? `<td rowspan="${dim.items.length}" ${td('font-weight:700;width:16%;')}>${esc(dim.dimension)}</td>` : '';
      body += `<tr>${dimCell}<td ${td('font-weight:700;width:28%;')}>${esc(it.option)}</td><td colspan="${kCols}" ${td()}>${esc(it.shareText)}</td></tr>`;
    });
  }
  return `<table${inline ? ` style="${tblStyle}"` : ' class="official-table official-mix-table"'}>
    <thead><tr><th colspan="2" ${td('font-weight:700;width:44%;')}>配置选项</th><th colspan="${kCols}" ${td('font-weight:700;width:56%;')}>比例</th></tr></thead>
    <tbody>${body}</tbody>
  </table>`;
}

function renderMinutesDocument(model, { inlineStyles = false, standalone = false } = {}) {
  const level = Number(model.level);
  const months = model.periodMonths;
  const shortHdrs = minutesShortMonthHeaders(months);
  const curMo = state?.current_month || model.period || '';
  const [line1, line2] = minutesDocTitleLines(model);
  const flatModels = model.brandRows.flatMap(b => b.models);
  const timeText = model.meetingTime || minutesDefaultTime(model.meetingDate);

  const agenda = [];
  if (model.sections.monthlyTable) {
    for (const m of flatModels) {
      const hasMix = level === 3 && model.sections.optionMix && m.optionMix?.length > 0;
      agenda.push(level === 3
        ? (hasMix ? `${m.model}销售预测、选配项审视` : `${m.model}销售预测审视`)
        : `${m.brand} ${m.model}销售预测审视`);
    }
  }
  if (level === 2 && model.sections.grandTotal && flatModels.length) {
    agenda.push('所有车型销售预测合计');
  }

  const inline = Boolean(inlineStyles);
  const td = (extra = '') => inline ? `style="border:1px solid #000;padding:5px 4px;text-align:center;vertical-align:middle;background:#fff;color:#000;${extra}"` : (extra ? `style="${extra}"` : '');
  const tdFill = (fill, extra = '') => inline ? `style="border:1px solid #000;padding:5px 4px;text-align:center;vertical-align:middle;background:${fill};color:#000;${extra}"` : `style="background:${fill};${extra}"`;
  const tblAttr = inline ? ' style="width:100%;border-collapse:collapse;border:1px solid #000;border-top:1.5px solid #000;border-bottom:1.5px solid #000;background:#fff;font-family:SimSun,\'宋体\',serif;font-size:12px;color:#000;margin:6px 0 10px;"' : ' class="official-table"';
  const h1Attr = inline ? ' style="font-family:SimSun,\'宋体\',serif;font-size:16px;font-weight:700;color:#000;margin:16px 0 8px;"' : ' class="official-h1"';
  const h2Attr = inline ? ' style="font-family:SimSun,\'宋体\',serif;font-size:14px;font-weight:400;color:#000;margin:10px 0 6px;"' : ' class="official-h2"';
  const pAttr = inline ? ' style="font-family:SimSun,\'宋体\',serif;font-size:14px;color:#000;text-indent:2em;line-height:1.65;margin:4px 0 7px;"' : ' class="official-p"';
  const pFlushAttr = inline ? ' style="font-family:SimSun,\'宋体\',serif;font-size:14px;color:#000;line-height:1.65;margin:4px 0 7px;"' : ' class="official-p flush"';

  let secNo = 0;
  const h1 = text => {
    secNo++;
    return `<h2${h1Attr}>${minutesCnNum(secNo)}、${esc(text)}</h2>`;
  };

  let bodyHtml = '';
  if (model.sections.monthlyTable && months.length) {
    for (const m of flatModels) {
      const hasMix = level === 3 && model.sections.optionMix && m.optionMix?.length > 0;
      const disp = level === 3 ? m.model : `${m.brand} ${m.model}`;
      bodyHtml += h1(level === 3
        ? (hasMix ? `${m.model}销售预测、选配比例审视` : `${m.model}销售预测审视`)
        : `${m.brand} ${m.model}销售预测审视`);
      if (hasMix) bodyHtml += `<h3${h2Attr}>1、${esc(m.model)}销售预测：</h3>`;
      bodyHtml += `<p${pAttr}>${esc(minutesBuildConclusionSentence(disp, months, m.total, m.baseTotal, m.delta, model.baselineLabel))}</p>`;

      const hasModelBase = model.hasBaseline && months.some(mo => m.baseMonthly[mo] != null);
      const vRows = !model.includeVersions ? '' : (m.versions || []).map(v =>
        `<tr><td ${td('text-align:left;padding-left:8px;')}>${esc(v.version)}</td>${months.map(mo => `<td ${td()}>${v.monthly[mo] == null ? '—' : fmt(v.monthly[mo])}</td>`).join('')}<td ${td()}>${v.total == null ? '—' : fmt(v.total)}</td></tr>`
      ).join('');
      const bRow = !hasModelBase ? '' :
        `<tr><td ${td('font-weight:700;')}>上期</td>${months.map(mo => `<td ${tdFill('#E7E6E6')}>${m.baseMonthly[mo] == null ? '—' : fmt(m.baseMonthly[mo])}</td>`).join('')}<td ${tdFill('#E7E6E6')}>${m.baseTotal == null ? '—' : fmt(m.baseTotal)}</td></tr>`;

      bodyHtml += `<table${tblAttr}>
        <thead><tr><th ${td('font-weight:700;')}>车型</th>${shortHdrs.map(h => `<th ${td('font-weight:700;')}>${esc(h)}</th>`).join('')}<th ${td('font-weight:700;')}>合计</th></tr></thead>
        <tbody>
          <tr><td ${td('font-weight:700;')}>${esc(m.model)}</td>${months.map(mo => {
            const isPast = Boolean(curMo && /^\d{4}-\d{2}$/.test(mo) && mo < curMo);
            return `<td ${tdFill(isPast ? '#E7E6E6' : '#FCE4E4')}>${m.monthly[mo] == null ? '—' : fmt(m.monthly[mo])}</td>`;
          }).join('')}<td ${tdFill('#FCE4E4', `font-weight:700;color:${m.total != null ? '#C00000' : '#000'};`)}>${m.total == null ? '—' : fmt(m.total)}</td></tr>
          ${vRows}
          ${bRow}
        </tbody>
      </table>`;

      if (hasMix) {
        const basisNote = model.optionMixBasisLabel ? `（${model.optionMixBasisLabel}）` : '';
        bodyHtml += `<h3${h2Attr}>2、${esc(m.model)}选配比例审视：</h3>`;
        bodyHtml += `<p${pFlushAttr}>${esc(`${m.model}选配比例参考近期锁单情况${basisNote}整理如下表。`)}</p>`;
        bodyHtml += renderOptionMixHtmlTable(m.optionMix, inline);
      } else if (level === 3 && model.sections.optionMix && typeof optionMix !== 'undefined' && !optionMix && !optionMixError) {
        bodyHtml += `<p${pFlushAttr}>正在读取锁单选配比例…</p>`;
      }
    }
  }

  // L2 ONLY: 所有车型销售预测合计
  if (level === 2 && model.sections.grandTotal && months.length && flatModels.length) {
    bodyHtml += h1('所有车型销售预测合计');
    const brandParts = model.brandRows.filter(b => b.total != null).map(b => `${b.brand}${fmt(b.total)}台`);
    const baseShort = minutesBaseShort(model.baselineLabel);
    let dTxt = '';
    if (model.hasBaseline && model.grandDelta != null && model.grandBase != null) {
      if (model.grandDelta > 0) dTxt = `，较${baseShort}增加${fmt(model.grandDelta)}台（${minutesPct(model.grandDelta, model.grandBase)}）`;
      else if (model.grandDelta < 0) dTxt = `，较${baseShort}减少${fmt(Math.abs(model.grandDelta))}台（${minutesPct(model.grandDelta, model.grandBase)}）`;
      else dTxt = `，较${baseShort}持平`;
    }
    bodyHtml += `<p${pAttr}>${esc(`汇总全部${model.brandRows.length}个品牌、${flatModels.length}款车型，本期（${minutesMonthRangeShort(months)}）预测总量合计${model.grandTotal == null ? '待定' : fmt(model.grandTotal) + '台'}${dTxt}。${brandParts.length ? `其中，${brandParts.join('，')}。` : ''}`)}</p>`;

    let gBody = '';
    for (const b of model.brandRows) {
      const span = b.models.length + 1;
      b.models.forEach((m, ri) => {
        gBody += `<tr>${ri === 0 ? `<td rowspan="${span}" ${td('font-weight:700;')}>${esc(b.brand)}</td>` : ''}<td ${td()}>${esc(m.model)}</td>${months.map(mo => {
          const isPast = Boolean(curMo && /^\d{4}-\d{2}$/.test(mo) && mo < curMo);
          return `<td ${tdFill(isPast ? '#E7E6E6' : '#FFFFFF')}>${m.monthly[mo] == null ? '—' : fmt(m.monthly[mo])}</td>`;
        }).join('')}<td ${td('font-weight:700;')}>${m.total == null ? '—' : fmt(m.total)}</td></tr>`;
      });
      gBody += `<tr><td ${td('font-weight:700;')}>小计</td>${months.map(mo => {
        const isPast = Boolean(curMo && /^\d{4}-\d{2}$/.test(mo) && mo < curMo);
        return `<td ${tdFill(isPast ? '#E7E6E6' : '#FCE4E4', 'font-weight:700;')}>${b.monthly[mo] == null ? '—' : fmt(b.monthly[mo])}</td>`;
      }).join('')}<td ${tdFill('#FCE4E4', 'font-weight:700;color:#C00000;')}>${b.total == null ? '—' : fmt(b.total)}</td></tr>`;
    }
    gBody += `<tr><td colspan="2" ${td('font-weight:700;')}>所有车型总计</td>${model.grandMonths.map((v, i) => {
      const isPast = Boolean(curMo && /^\d{4}-\d{2}$/.test(months[i]) && months[i] < curMo);
      return `<td ${tdFill(isPast ? '#E7E6E6' : '#FCE4E4', 'font-weight:700;color:#C00000;')}>${v == null ? '—' : fmt(v)}</td>`;
    }).join('')}<td ${tdFill('#FCE4E4', 'font-weight:700;color:#C00000;')}>${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td></tr>`;
    if (model.hasBaseline) {
      gBody += `<tr><td colspan="2" ${td('font-weight:700;')}>上期总计</td>${model.grandBaseMonths.map(v => `<td ${tdFill('#E7E6E6')}>${v == null ? '—' : fmt(v)}</td>`).join('')}<td ${tdFill('#E7E6E6')}>${model.grandBase == null ? '—' : fmt(model.grandBase)}</td></tr>`;
      gBody += `<tr><td colspan="2" ${td('font-weight:700;')}>较上期变化</td>${months.map((_, i) => {
        const cur = model.grandMonths[i];
        const prev = model.grandBaseMonths[i];
        const d = cur != null && prev != null ? cur - prev : null;
        return `<td ${td(d ? 'font-weight:700;color:#C00000;' : '')}>${d != null ? minutesSigned(d) : '—'}</td>`;
      }).join('')}<td ${td(model.grandDelta ? 'font-weight:700;color:#C00000;' : '')}>${minutesSigned(model.grandDelta)}</td></tr>`;
    }
    bodyHtml += `<table${tblAttr}>
      <thead><tr><th ${td('font-weight:700;')}>品牌</th><th ${td('font-weight:700;')}>车型</th>${shortHdrs.map(h => `<th ${td('font-weight:700;')}>${esc(h)}</th>`).join('')}<th ${td('font-weight:700;')}>合计</th></tr></thead>
      <tbody>${gBody}</tbody>
    </table>`;
  }

  if (model.sections.resolutions && model.resolutions.length) {
    bodyHtml += h1('会议决议事项');
    model.resolutions.forEach((line, i) => {
      bodyHtml += `<p${pAttr}>${esc(`${i + 1}、${line}`)}</p>`;
    });
  }

  if (model.sections.actions) {
    bodyHtml += h1('遗留问题');
    const list = model.actions.length ? model.actions : [{ task: '', owner: '', due: '' }];
    bodyHtml += `<table${tblAttr}>
      <thead><tr><th ${td('font-weight:700;width:10%;')}>序号</th><th ${td('font-weight:700;width:56%;')}>问题描述</th><th ${td('font-weight:700;width:16%;')}>责任人</th><th ${td('font-weight:700;width:18%;')}>建议完成时间</th></tr></thead>
      <tbody>${list.map((a, i) => `<tr><td ${td()}>${i + 1}</td><td ${td('text-align:left;padding-left:8px;')}>${esc(a.task)}</td><td ${td()}>${esc(a.owner)}</td><td ${td()}>${esc(a.due)}</td></tr>`).join('')}</tbody>
    </table>`;
  }

  const cnDt = minutesCnDate(model.meetingDate || (model.generatedAt || '').slice(0, 10));
  const hdrTitle = line2.includes(line1) ? line2 : `${line1}${line2}`;

  const doc = inline
    ? `<div style="max-width:800px;margin:0 auto;padding:36px 42px;background:#fff;border:1px solid #000;color:#000;font-family:SimSun,'宋体',serif;font-size:14px;line-height:1.6;">
        <div style="text-align:center;font-size:11px;color:#595959;padding-bottom:5px;border-bottom:1px solid #8c8c8c;margin-bottom:22px;">${esc(hdrTitle)}</div>
        <div style="text-align:center;font-size:26px;font-weight:400;color:#000;line-height:1.45;margin-bottom:18px;">${esc(line1)}<br>${esc(line2)}</div>
        <table style="width:100%;border-collapse:collapse;border:1px solid #000;border-top:2.5px solid #000;margin-bottom:16px;font-size:14px;">
          <tr><td style="border:1px solid #000;width:18%;text-align:justify;text-align-last:justify;font-weight:700;padding:7px 14px;">时间</td><td style="border:1px solid #000;padding:7px 10px;">${esc(timeText)}</td></tr>
          <tr><td style="border:1px solid #000;text-align:justify;text-align-last:justify;font-weight:700;padding:7px 14px;">地点</td><td style="border:1px solid #000;padding:7px 10px;">${esc(model.location)}</td></tr>
          <tr><td style="border:1px solid #000;text-align:justify;text-align-last:justify;font-weight:700;padding:7px 14px;">召集人</td><td style="border:1px solid #000;padding:7px 10px;">${esc(model.host)}</td></tr>
          <tr><td style="border:1px solid #000;text-align:justify;text-align-last:justify;font-weight:700;padding:12px 14px;">出席情况</td><td style="border:1px solid #000;padding:12px 10px;">${esc(model.attendees)}</td></tr>
          <tr><td style="border:1px solid #000;text-align:justify;text-align-last:justify;font-weight:700;padding:7px 14px;">纪要整理</td><td style="border:1px solid #000;padding:7px 10px;">${esc(model.author)}</td></tr>
          <tr><td style="border:1px solid #000;text-align:justify;text-align-last:justify;font-weight:700;padding:7px 14px;">纪要审核</td><td style="border:1px solid #000;padding:7px 10px;">${esc(model.reviewer)}</td></tr>
          <tr><td style="border:1px solid #000;text-align:justify;text-align-last:justify;font-weight:700;padding:7px 14px;">议题</td><td style="border:1px solid #000;padding:7px 10px;">${agenda.length ? agenda.map((a, i) => `<div>${i + 1}. ${esc(a)}</div>`).join('') : '—'}</td></tr>
        </table>
        ${bodyHtml}
        <table style="width:100%;border-collapse:collapse;border-top:1px solid #000;border-bottom:1px solid #000;margin-top:24px;font-family:SimSun,'宋体',serif;font-size:14px;">
          <tr><td style="border-bottom:1px solid #000;padding:7px 2px;">报送：${esc(model.reportTo)}</td></tr>
          <tr><td style="border-bottom:1px solid #000;padding:7px 2px;height:52px;vertical-align:top;">主送：${esc(model.mainTo)}</td></tr>
          <tr><td style="padding:7px 2px;">抄送：${esc(model.ccTo)}</td></tr>
        </table>
        ${cnDt ? `<div style="text-align:right;margin-top:14px;font-family:SimSun,'宋体',serif;font-size:14px;">${esc(cnDt)}</div>` : ''}
      </div>`
    : `<article class="minutes-paper official-doc">
        <div class="official-running-header">${esc(hdrTitle)}</div>
        <h1 class="official-title">${esc(line1)}<br>${esc(line2)}</h1>
        <table class="official-meta-table">
          <tbody>
            <tr><th>时间</th><td>${esc(timeText)}</td></tr>
            <tr><th>地点</th><td>${esc(model.location)}</td></tr>
            <tr><th>召集人</th><td>${esc(model.host)}</td></tr>
            <tr class="tall-row"><th>出席情况</th><td>${esc(model.attendees)}</td></tr>
            <tr><th>纪要整理</th><td>${esc(model.author)}</td></tr>
            <tr><th>纪要审核</th><td>${esc(model.reviewer)}</td></tr>
            <tr><th>议题</th><td>${agenda.length ? `<ol class="official-agenda">${agenda.map(a => `<li>${esc(a)}</li>`).join('')}</ol>` : '—'}</td></tr>
          </tbody>
        </table>
        <div class="official-body">${bodyHtml}</div>
        <table class="official-signoff-table">
          <tbody>
            <tr><td>报送：${esc(model.reportTo)}</td></tr>
            <tr class="main-to-row"><td>主送：${esc(model.mainTo)}</td></tr>
            <tr><td>抄送：${esc(model.ccTo)}</td></tr>
          </tbody>
        </table>
        ${cnDt ? `<div class="signoff-date">${esc(cnDt)}</div>` : ''}
        <div class="official-running-footer"><span>${esc(model.meetingDate || (model.generatedAt || '').slice(0, 10))}</span><span>第 1 页 共 1 页</span></div>
      </article>`;

  if (!standalone) return doc;
  const embeddedCss = `
    *{box-sizing:border-box}
    body{margin:0;padding:24px 16px;background:#e9eef5;color:#000;font-family:SimSun,"宋体",serif}
    .minutes-paper.official-doc{max-width:820px;margin:0 auto;padding:38px 46px 32px;background:#fff;border:1px solid #cfcfcf;color:#000;font-size:14px;line-height:1.6}
    .official-running-header{text-align:center;font-size:11px;color:#595959;padding-bottom:6px;border-bottom:1px solid #8c8c8c;margin-bottom:24px}
    .official-title{margin:0 0 20px;text-align:center;font-family:SimSun,"宋体",serif;font-size:26px;font-weight:400;color:#000;line-height:1.45}
    .official-meta-table{width:100%;border-collapse:collapse;border:1px solid #000;border-top:2.5px solid #000;margin-bottom:18px;font-size:14px}
    .official-meta-table th,.official-meta-table td{border:1px solid #000;padding:7px 10px;background:#fff;color:#000;vertical-align:middle}
    .official-meta-table th{width:18%;padding:7px 14px;text-align:justify;text-align-last:justify;font-weight:700;white-space:nowrap}
    .official-meta-table tr.tall-row td,.official-meta-table tr.tall-row th{height:52px}
    .official-agenda{margin:0;padding-left:18px;line-height:1.65}
    .official-h1{margin:16px 0 8px;font-family:SimSun,"宋体",serif;font-size:16px;font-weight:700;color:#000}
    .official-h2{margin:10px 0 6px;font-family:SimSun,"宋体",serif;font-size:14px;font-weight:400;color:#000}
    .official-p{margin:4px 0 7px;font-family:SimSun,"宋体",serif;font-size:14px;color:#000;text-indent:2em;line-height:1.65}
    .official-p.flush{text-indent:0}
    .official-table{width:100%;border-collapse:collapse;border:1px solid #000;border-top:1.5px solid #000;border-bottom:1.5px solid #000;margin:6px 0 12px;font-size:12px;font-family:SimSun,"宋体",serif;color:#000;background:#fff}
    .official-table th,.official-table td{border:1px solid #000;padding:5px 4px;text-align:center;vertical-align:middle;color:#000}
    .official-table th{font-weight:700;background:#fff}
    .official-signoff-table{width:100%;border-collapse:collapse;border-top:1px solid #000;border-bottom:1px solid #000;margin-top:24px;font-family:SimSun,"宋体",serif;font-size:14px;color:#000}
    .official-signoff-table td{border-bottom:1px solid #000;padding:7px 2px;background:#fff}
    .official-signoff-table tr.main-to-row td{height:54px;vertical-align:top}
    .official-signoff-table tr:last-child td{border-bottom:0}
    .signoff-date{text-align:right;margin-top:14px;font-family:SimSun,"宋体",serif;font-size:14px;color:#000}
    .official-running-footer{margin-top:24px;padding-top:6px;border-top:1px solid #8c8c8c;display:flex;justify-content:space-between;font-size:11px;color:#595959}
    @media print{@page{size:A4 portrait;margin:12mm}body{padding:0;background:#fff}.minutes-paper.official-doc{max-width:none;border:0;padding:0;-webkit-print-color-adjust:exact;print-color-adjust:exact}}
  `;
  return `<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(line2)}</title><style>${embeddedCss}</style></head><body>${doc}</body></html>`;
}

// ---------------------------------------------------------------------------
// Huawei-Style 16:9 PPT Deck Preview (inline SVG combo & column charts)
// ---------------------------------------------------------------------------

function minutesSvgClusteredBars(title, cats, seriesList) {
  const W = 800;
  const H = 220;
  const padL = 52;
  const padR = 18;
  const padT = 30;
  const padB = 40;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const maxVal = Math.max(10, ...seriesList.flatMap(s => s.values)) * 1.2;
  const n = Math.max(1, cats.length);
  const groupW = pw / n;
  const sc = seriesList.length || 1;
  const barW = Math.min(28, (groupW * 0.72) / sc);
  const gap = 3;
  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const y = padT + ph - (ph * i) / 4;
    const v = Math.round((maxVal * i) / 4);
    grid += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#E5E7EB" stroke-width="1"/>`;
    grid += `<text x="${padL - 6}" y="${y + 3}" text-anchor="end" font-size="10" fill="#595959">${v.toLocaleString()}</text>`;
  }
  let bars = '';
  cats.forEach((cat, ci) => {
    const cx = padL + ci * groupW + groupW / 2;
    const totalW = sc * barW + (sc - 1) * gap;
    seriesList.forEach((s, si) => {
      const val = Number(s.values[ci]) || 0;
      const bh = (val / maxVal) * ph;
      const bx = cx - totalW / 2 + si * (barW + gap);
      const by = padT + ph - bh;
      bars += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0, bh).toFixed(1)}" fill="${s.color}"/>`;
      if (cats.length <= 12 && val > 0) {
        bars += `<text x="${(bx + barW / 2).toFixed(1)}" y="${(by - 3).toFixed(1)}" text-anchor="middle" font-size="9" font-weight="${si === sc - 1 ? 700 : 400}" fill="${si === sc - 1 ? '#333333' : '#595959'}">${Math.round(val).toLocaleString()}</text>`;
      }
    });
    bars += `<text x="${cx.toFixed(1)}" y="${padT + ph + 15}" text-anchor="middle" font-size="10" fill="#595959">${esc(cat)}</text>`;
  });
  const legend = seriesList.map((s, i) => `<g transform="translate(${W / 2 - seriesList.length * 46 + i * 96},${H - 12})"><rect width="10" height="8" y="-7" fill="${s.color}"/><text x="14" font-size="10" fill="#333333">${esc(s.name)}</text></g>`).join('');
  return `<svg viewBox="0 0 ${W} ${H}" class="hw-svg-chart" role="img" aria-label="${esc(title)}">
    <text x="${W / 2}" y="18" text-anchor="middle" font-size="12" font-weight="700" fill="#333333">${esc(title)}</text>
    ${grid}${bars}<line x1="${padL}" y1="${padT + ph}" x2="${W - padR}" y2="${padT + ph}" stroke="#D9DDE3" stroke-width="1"/>${legend}
  </svg>`;
}

function minutesSvgComboTrend(wt) {
  const W = 800;
  const H = 225;
  const padL = 48;
  const padR = 44;
  const padT = 30;
  const padB = 42;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const n = Math.max(1, wt.periods.length);
  const step = pw / n;
  const barW = Math.min(20, step * 0.56);
  const maxTotal = Math.max(10, ...(wt.totals || [10])) * 1.24;

  let grid = '';
  for (let i = 0; i <= 5; i++) {
    const y = padT + ph - (ph * i) / 5;
    const lv = Math.round((maxTotal * i) / 5);
    const rv = i * 20;
    grid += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#E5E7EB" stroke-width="1"/>`;
    grid += `<text x="${padL - 6}" y="${y + 3}" text-anchor="end" font-size="9.5" fill="#595959">${lv.toLocaleString()}</text>`;
    if (wt.series?.length) {
      grid += `<text x="${W - padR + 6}" y="${y + 3}" text-anchor="start" font-size="9.5" fill="#595959">${rv}%</text>`;
    }
  }

  let bars = '';
  const pts = [];
  let labels = '';
  for (let i = 0; i < n; i++) {
    const cx = padL + i * step + step / 2;
    let stackY = padT + ph;
    (wt.series || []).forEach((s, si) => {
      const ratio = Math.max(0, Math.min(1, Number(s.values[i]) || 0));
      const bh = ratio * ph;
      stackY -= bh;
      if (bh > 0.4) {
        bars += `<rect x="${(cx - barW / 2).toFixed(1)}" y="${stackY.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${MINUTES_MIX_PALETTE[si % MINUTES_MIX_PALETTE.length]}"/>`;
      }
    });
    const tot = Number(wt.totals[i]) || 0;
    const ly = padT + ph - (tot / maxTotal) * ph;
    pts.push(`${cx.toFixed(1)},${ly.toFixed(1)}`);
    if (n <= 14 || i % 2 === 0 || i === n - 1) {
      labels += `<text x="${cx.toFixed(1)}" y="${(ly - 5).toFixed(1)}" text-anchor="middle" font-size="8.5" font-weight="700" fill="#C00000">${Math.round(tot).toLocaleString()}</text>`;
    }
    labels += `<text x="${cx.toFixed(1)}" y="${padT + ph + 14}" text-anchor="middle" font-size="9" fill="#595959">${esc(wt.periods[i])}</text>`;
  }

  const lineSvg = `<polyline fill="none" stroke="#0070C0" stroke-width="2.2" points="${pts.join(' ')}"/>`;
  const legItems = [
    ...(wt.series || []).map((s, si) => ({ name: s.name, color: MINUTES_MIX_PALETTE[si % MINUTES_MIX_PALETTE.length], line: false })),
    { name: '总计', color: '#0070C0', line: true },
  ];
  const legWidth = legItems.length * 76;
  const legend = legItems.map((it, i) => {
    const lx = W / 2 - legWidth / 2 + i * 76;
    return it.line
      ? `<g transform="translate(${lx},${H - 12})"><line x1="0" y1="-3" x2="14" y2="-3" stroke="${it.color}" stroke-width="2.2"/><text x="18" font-size="9.5" fill="#333333">${esc(it.name)}</text></g>`
      : `<g transform="translate(${lx},${H - 12})"><rect width="10" height="8" y="-7" fill="${it.color}"/><text x="14" font-size="9.5" fill="#333333">${esc(it.name)}</text></g>`;
  }).join('');

  return `<svg viewBox="0 0 ${W} ${H}" class="hw-svg-chart" role="img" aria-label="${esc(wt.title)}">
    <text x="${W / 2}" y="18" text-anchor="middle" font-size="12" font-weight="700" fill="#333333">${esc(wt.title)}</text>
    ${grid}${bars}${lineSvg}${labels}<line x1="${padL}" y1="${padT + ph}" x2="${W - padR}" y2="${padT + ph}" stroke="#D9DDE3" stroke-width="1"/>${legend}
  </svg>`;
}

function minutesPaginateBrands(brandRows, maxBrands = 2, maxDataRows = 12) {
  const pages = [];
  let cur = [];
  let curRows = 0;
  for (const b of brandRows) {
    const br = b.models.length + 1;
    if (cur.length && (cur.length >= maxBrands || curRows + br > maxDataRows)) {
      pages.push(cur);
      cur = [];
      curRows = 0;
    }
    cur.push(b);
    curRows += br;
  }
  if (cur.length) pages.push(cur);
  return pages;
}

function minutesSvgMiniDualBars(title, months, locks, plans) {
  const W = 200;
  const H = 128;
  const padL = 28;
  const padR = 6;
  const padT = 32;
  const padB = 20;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const all = [...locks, ...plans].map(v => Number(v) || 0);
  const maxVal = Math.max(10, ...all) * 1.15;
  const n = Math.max(1, months.length);
  const gw = pw / n;
  const bw = Math.min(8, (gw * 0.72) / 2);
  let grid = '';
  for (let i = 0; i <= 3; i++) {
    const y = padT + ph - (ph * i) / 3;
    grid += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#F2F2F2" stroke-width="1"/>`;
    if (i === 0 || i === 3) {
      grid += `<text x="${padL - 3}" y="${y + 2.5}" text-anchor="end" font-size="7" fill="#595959">${Math.round((maxVal * i) / 3).toLocaleString()}</text>`;
    }
  }
  let bars = '';
  months.forEach((mo, i) => {
    const cx = padL + i * gw + gw / 2;
    const lv = Number(locks[i]) || 0;
    const pv = Number(plans[i]) || 0;
    const lh = (lv / maxVal) * ph;
    const phh = (pv / maxVal) * ph;
    bars += `<rect x="${(cx - bw - 0.8).toFixed(1)}" y="${(padT + ph - lh).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(0, lh).toFixed(1)}" fill="#9DC3E6"/>`;
    bars += `<rect x="${(cx + 0.8).toFixed(1)}" y="${(padT + ph - phh).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(0, phh).toFixed(1)}" fill="#F8CBAD"/>`;
    bars += `<text x="${cx.toFixed(1)}" y="${padT + ph + 10}" text-anchor="middle" font-size="6.8" fill="#595959">${esc(minutesMonthShortCn(mo))}</text>`;
  });
  return `<div class="hw-mini-card"><svg viewBox="0 0 ${W} ${H}" class="hw-mini-svg" role="img" aria-label="${esc(title)}">
    <text x="${W / 2}" y="12" text-anchor="middle" font-size="9.5" font-weight="700" fill="#C00000">${esc(title)}</text>
    <g transform="translate(${W / 2 - 36},22)"><rect width="7" height="6" y="-5.5" fill="#9DC3E6"/><text x="10" font-size="7" fill="#595959">锁单</text><rect x="38" width="7" height="6" y="-5.5" fill="#F8CBAD"/><text x="48" font-size="7" fill="#595959">预测</text></g>
    ${grid}${bars}<line x1="${padL}" y1="${padT + ph}" x2="${W - padR}" y2="${padT + ph}" stroke="#D9DDE3" stroke-width="1"/>
  </svg></div>`;
}

function renderMinutesDeck(model) {
  const months = model.periodMonths;
  const shortHdrs = minutesShortMonthHeaders(months);
  const yearBlocks = minutesSplitYearBlocks(months);
  const periodShort = minutesMonthRangeShort(months);
  const hasBase = model.hasBaseline;
  const baseShort = minutesBaseShort(model.baselineLabel);
  const slides = [];

  // Slide 1: Clean Part Divider (Image 3)
  let coverTitle = (model.title || '').trim() || `${model.scopeLabel || '鸿蒙智行'}${periodShort}销售预测审视`;
  if (!coverTitle.startsWith('Part')) coverTitle = `Part 1、${coverTitle}`;
  const coverFoot = [model.scopeLabel, months.length ? `覆盖 ${minutesMonthRangeText(months)}` : '', model.meetingDate, model.host ? `召集人：${model.host}` : ''].filter(Boolean).join(' · ');
  slides.push({ body: `<div class="hw-cover"><h1>${esc(coverTitle)}</h1></div>`, foot: coverFoot });

  // Slide 2: Lock Overview + 2×4 small-multiples mini charts (Image 4)
  if (model.sections.lockOverview && model.lockOverview?.items?.length) {
    const ov = model.lockOverview;
    const items = ov.items.slice(0, 11);
    const lmShort = ov.latestMonth ? minutesMonthShortCn(ov.latestMonth) : '最新月';
    const planSum = minutesSumKnown(items.map(i => i.currentPlan));
    const periodSum = minutesSumKnown(items.map(i => i.periodTotal));
    const mtList = ov.monthlyTotals?.length ? ov.monthlyTotals : months.map((mo, i) => ({ month: mo, total: model.grandMonths[i] }));
    const mtParts = mtList.filter(x => x.total != null).map(x => `${minutesMonthShortCn(x.month)} ${minutesFmtWanShort(x.total)}`);
    const ovTable = `<table class="hw-table">
      <thead><tr><th></th><th>合计</th>${items.map(it => `<th>${esc(it.model)}</th>`).join('')}</tr></thead>
      <tbody>
        <tr><td><strong>${esc(lmShort)}新增锁单</strong></td><td class="hw-sky"><strong>${ov.totalLock == null ? '—' : fmt(ov.totalLock)}</strong></td>${items.map(it => `<td class="hw-sky"><strong>${it.lock == null ? '—' : fmt(it.lock)}</strong></td>`).join('')}</tr>
        <tr><td><strong>当月预测</strong></td><td class="hw-pink hw-red"><strong>${planSum == null ? '—' : fmt(planSum)}</strong></td>${items.map(it => `<td class="hw-pink hw-red"><strong>${it.currentPlan == null ? '—' : fmt(it.currentPlan)}</strong></td>`).join('')}</tr>
        <tr><td><strong>覆盖期预测合计</strong></td><td class="hw-pink hw-red"><strong>${periodSum == null ? '—' : fmt(periodSum)}</strong></td>${items.map(it => `<td class="hw-pink hw-red"><strong>${it.periodTotal == null ? '—' : fmt(it.periodTotal)}</strong></td>`).join('')}</tr>
      </tbody>
    </table>`;
    const miniItems = items.filter(it => it.trendMonths?.length).slice(0, 8);
    const bottomHtml = miniItems.length
      ? `<div class="hw-mini-grid cols-${miniItems.length <= 4 ? miniItems.length : (miniItems.length <= 6 ? 3 : 4)}">${miniItems.map(it => minutesSvgMiniDualBars(it.model, it.trendMonths, it.trendLocks || [], it.trendPlans || [])).join('')}</div>`
      : `<div class="hw-chart-box compact">${minutesSvgClusteredBars(`各车型${lmShort}锁单与当月预测对比`, items.map(i => i.model), [{ name: `${lmShort}锁单`, values: items.map(i => Number(i.lock) || 0), color: '#9DC3E6' }, { name: '当月预测', values: items.map(i => Number(i.currentPlan) || 0), color: '#F8CBAD' }])}</div>`;
    slides.push({
      body: `<h2 class="hw-title">${esc(model.scopeLabel || '智选车')}锁单及计划趋势：</h2>
        <p class="hw-lead">截至 ${esc(lmShort)}，合计锁单 <strong class="hw-red">${esc(minutesFmtWanOrTai(ov.totalLock))}</strong>；本次覆盖周期（${esc(periodShort)}）预测总计 <strong class="hw-red">${esc(minutesFmtWanOrTai(model.grandTotal))}</strong>。</p>
        ${mtParts.length ? `<p class="hw-lead-red">（${esc(mtParts.join('、'))}）</p>` : ''}
        ${ovTable}
        ${bottomHtml}`,
    });
  }

  // Slides 3..M: Per-Model Review Slides (media_1798682937795_3720cccd.jpg)
  const flatModels = model.brandRows.flatMap(b => b.models);
  if (model.sections.modelSlides && flatModels.length) {
    const colSpecs = [];
    for (const blk of yearBlocks) {
      blk.months.forEach((mo, j) => colSpecs.push({ kind: 'month', key: mo, blk, hdr: blk.headers[j] }));
      colSpecs.push({ kind: 'total', key: blk.totalLabel, blk, hdr: blk.totalLabel });
      if (hasBase) colSpecs.push({ kind: 'delta', key: blk.deltaLabel, blk, hdr: blk.deltaLabel });
    }
    flatModels.forEach((m, idx) => {
      const fullName = m.brand ? `${m.brand}${m.model}` : m.model;
      let mTitle;
      if (hasBase && m.delta != null) {
        const dir = m.delta === 0 ? '维持' : (m.delta > 0 ? '上调至' : '下调至');
        mTitle = `${idx + 1}、${fullName}：建议${periodShort}总量${dir}约 ${minutesFmtWanOrTai(m.total)}`;
      } else {
        mTitle = `${idx + 1}、${fullName}：${periodShort}销售预测约 ${minutesFmtWanOrTai(m.total)}`;
      }
      const chartHtml = m.weeklyLockTrend?.periods?.length
        ? minutesSvgComboTrend(m.weeklyLockTrend)
        : minutesSvgClusteredBars(`${m.model}分月销售预测对比`, shortHdrs, [
          ...(hasBase && months.some(mo => m.baseMonthly[mo] != null) ? [{ name: `${baseShort}预测`, values: months.map(mo => Number(m.baseMonthly[mo]) || 0), color: '#929AA5' }] : []),
          { name: '本期预测', values: months.map(mo => Number(m.monthly[mo]) || 0), color: '#0070C0' },
        ]);
      let progressHtml;
      if (m.recentLock) {
        const stockTxt = m.latestStock ? `最新${minutesMonthShortCn(m.latestStock.month)}末库存约 ${fmt(m.latestStock.value)}台。` : '';
        progressHtml = `<p class="hw-line-blue">当前进展：${model.salesThrough ? `截止 ${esc(model.salesThrough)}，` : ''}${esc(m.model)} ${esc(minutesMonthShortCn(m.recentLock.month))}锁单 <strong class="hw-red">${fmt(m.recentLock.value)}台</strong>。${esc(stockTxt)}</p>`;
      } else {
        const avgV = m.total != null && months.length ? Math.round(m.total / months.length) : null;
        progressHtml = `<p class="hw-line-blue">当前进展：${avgV != null ? `覆盖期月均预测约 ${fmt(avgV)}台。` : '暂无近期锁单与预测明细。'}</p>`;
      }
      let suggestText;
      if (hasBase && m.delta != null) {
        const dir = m.delta === 0 ? '维持' : (m.delta > 0 ? '上调至' : '下调至');
        const pk = m.peaks?.length ? ` 主要变动月份：${m.peaks.slice(0, 3).map(p => `${minutesMonthShortCn(p.month)} ${minutesSigned(p.delta)}`).join('、')}。` : '';
        suggestText = `本期建议：建议${periodShort}总量${dir}约 ${minutesFmtWanOrTai(m.total)}${m.delta === 0 ? '' : `（较${baseShort} ${minutesSigned(m.delta)}台${m.baseTotal ? `，${minutesPct(m.delta, m.baseTotal)}` : ''}）`}。${pk}`;
      } else {
        suggestText = `本期建议：${periodShort}预测总量约 ${minutesFmtWanOrTai(m.total)}。`;
      }
      const hasMBase = hasBase && months.some(mo => m.baseMonthly[mo] != null);
      const msNote = m.stageMilestones?.length ? `<div class="hw-milestones">${m.stageMilestones.map(ms => `<span>▼ ${esc(ms.label.replace(/\n/g, ' '))}</span>`).join('')}</div>` : '';
      const sopTable = `<table class="hw-table hw-model-table">
        <thead><tr>
          <th colspan="2">${esc(m.model)}</th>
          ${colSpecs.map(cs => `<th class="${cs.kind === 'delta' ? 'hw-th-plain' : ''}">${esc(cs.hdr)}</th>`).join('')}
        </tr></thead>
        <tbody>
          <tr>
            <td rowspan="${hasMBase ? 2 : 1}" class="hw-sop-lbl"><strong>销售预测<br>(S&amp;OP)</strong></td>
            <td><strong>${esc(m.model)}合计</strong></td>
            ${colSpecs.map(cs => {
              if (cs.kind === 'month') return `<td class="hw-warm hw-red"><strong>${m.monthly[cs.key] == null ? '—' : fmt(m.monthly[cs.key])}</strong></td>`;
              if (cs.kind === 'total') { const v = minutesSumBlock(m.monthly, cs.blk.months); return `<td class="hw-warm hw-red"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
              const bt = minutesSumBlock(m.monthly, cs.blk.months);
              const bp = minutesSumBlock(m.baseMonthly, cs.blk.months);
              const d = bt != null && bp != null ? bt - bp : null;
              return `<td class="${d ? 'hw-red' : 'hw-muted'}"><strong>${minutesSigned(d)}</strong></td>`;
            }).join('')}
          </tr>
          ${hasMBase ? `<tr>
            <td><strong>${esc(baseShort)}</strong></td>
            ${colSpecs.map(cs => {
              if (cs.kind === 'month') return `<td class="hw-gray-past"><strong>${m.baseMonthly[cs.key] == null ? '—' : fmt(m.baseMonthly[cs.key])}</strong></td>`;
              if (cs.kind === 'total') { const v = minutesSumBlock(m.baseMonthly, cs.blk.months); return `<td class="hw-gray-past"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
              return `<td class="hw-white"></td>`;
            }).join('')}
          </tr>` : ''}
        </tbody>
      </table>`;
      slides.push({
        body: `<h2 class="hw-title sm">${esc(mTitle)}</h2>
          <div class="hw-chart-box">${chartHtml}</div>
          <div class="hw-commentary">${progressHtml}<p class="hw-line-red">${esc(suggestText)}</p></div>
          ${msNote}
          ${sopTable}`,
      });
    });
  }

  // Slides M+1..M+K: Brand-Grouped Summary Slides (Images 5 & 6 1:1)
  if (model.sections.summarySlides && model.brandRows.length && months.length) {
    const pages = minutesPaginateBrands(model.brandRows, 2, 12);
    const colSpecs = [];
    for (const blk of yearBlocks) {
      blk.months.forEach((mo, j) => colSpecs.push({ kind: 'month', key: mo, blk, hdr: blk.headers[j] }));
      colSpecs.push({ kind: 'total', key: blk.totalLabel, blk, hdr: blk.totalLabel });
      if (hasBase) {
        colSpecs.push({ kind: 'base', key: blk.baseLabel, blk, hdr: blk.baseLabel });
        colSpecs.push({ kind: 'delta', key: blk.deltaLabel, blk, hdr: '变化' });
      }
    }
    const gMap = Object.fromEntries(months.map((mo, i) => [mo, model.grandMonths[i]]));
    const gbMap = Object.fromEntries(months.map((mo, i) => [mo, model.grandBaseMonths[i]]));
    let bSeq = 0;
    pages.forEach((pBrands, pIdx) => {
      const isLast = pIdx === pages.length - 1;
      const suffix = pages.length > 1 ? `（${pIdx + 1}）` : '';
      const tParts = pBrands.map(b => `${b.brand} ${minutesFmtWanOrTai(minutesSumBlock(b.monthly, yearBlocks[0].months))}`).join('；');
      const leadLines = [];
      if (pIdx === 0) leadLines.push('<p class="hw-lead-line">经讨论，本期建议各车型预测如下表。其中，</p>');
      for (const b of pBrands) {
        bSeq++;
        const mp = b.models.slice(0, 6).map(m => `${m.model} ${minutesFmtWanOrTai(minutesSumBlock(m.monthly, yearBlocks[0].months))}`).join('；') + (b.models.length > 6 ? ' 等' : '');
        const extraY = yearBlocks.slice(1).map(blk => `。${blk.totalLabel} ${minutesFmtWanOrTai(minutesSumBlock(b.monthly, blk.months))}`).join('');
        leadLines.push(`<p class="hw-lead-line">${bSeq}）${esc(b.brand)}：${esc(mp)}；<strong class="hw-red">合计 ${esc(minutesFmtWanOrTai(minutesSumBlock(b.monthly, yearBlocks[0].months)))}${esc(extraY)}</strong>。</p>`);
      }
      if (isLast) {
        const firstTot = minutesFmtWanOrTai(minutesSumBlock(gMap, yearBlocks[0].months));
        const rest = yearBlocks.slice(1).map(blk => `${blk.totalLabel} ${minutesFmtWanOrTai(minutesSumBlock(gMap, blk.months))}`).join('。');
        const gTxt = yearBlocks.length > 1 ? `综上，${yearBlocks[0].totalLabel}总计 ${firstTot}。${rest}。` : `综上，本期全盘预测总计 ${firstTot}。`;
        leadLines.push(`<p class="hw-lead-line hw-red">${esc(gTxt)}</p>`);
      }
      let sBody = '';
      for (const b of pBrands) {
        const span = b.models.length + 1;
        b.models.forEach((m, ri) => {
          sBody += `<tr>
            ${ri === 0 ? `<td rowspan="${span}"><strong>${esc(b.brand)}</strong></td>` : ''}
            <td><strong>${esc(m.model)}</strong></td>
            ${colSpecs.map(cs => {
              if (cs.kind === 'month') return `<td>${m.monthly[cs.key] == null ? '—' : fmt(m.monthly[cs.key])}</td>`;
              if (cs.kind === 'total') { const v = minutesSumBlock(m.monthly, cs.blk.months); return `<td class="hw-red"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
              if (cs.kind === 'base') { const v = minutesSumBlock(m.baseMonthly, cs.blk.months); return `<td class="hw-gray-prev">${v == null ? '—' : fmt(v)}</td>`; }
              const bt = minutesSumBlock(m.monthly, cs.blk.months);
              const bp = minutesSumBlock(m.baseMonthly, cs.blk.months);
              const d = bt != null && bp != null ? bt - bp : null;
              return `<td class="${d ? 'hw-red' : 'hw-muted'}">${d ? `<strong>${minutesSigned(d)}</strong>` : minutesSigned(d)}</td>`;
            }).join('')}
          </tr>`;
        });
        sBody += `<tr>
          <td><strong>合计</strong></td>
          ${colSpecs.map(cs => {
            if (cs.kind === 'month') return `<td class="hw-red"><strong>${b.monthly[cs.key] == null ? '—' : fmt(b.monthly[cs.key])}</strong></td>`;
            if (cs.kind === 'total') { const v = minutesSumBlock(b.monthly, cs.blk.months); return `<td class="hw-warm hw-red"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
            if (cs.kind === 'base') { const v = minutesSumBlock(b.baseMonthly, cs.blk.months); return `<td class="hw-gray-past"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
            const bt = minutesSumBlock(b.monthly, cs.blk.months);
            const bp = minutesSumBlock(b.baseMonthly, cs.blk.months);
            const d = bt != null && bp != null ? bt - bp : null;
            return `<td class="${d ? 'hw-red' : 'hw-muted'}"><strong>${minutesSigned(d)}</strong></td>`;
          }).join('')}
        </tr>`;
      }
      if (isLast) {
        sBody += `<tr>
          <td colspan="2"><strong>本期总计</strong></td>
          ${colSpecs.map(cs => {
            if (cs.kind === 'month') return `<td class="hw-pink hw-red"><strong>${gMap[cs.key] == null ? '—' : fmt(gMap[cs.key])}</strong></td>`;
            if (cs.kind === 'total') { const v = minutesSumBlock(gMap, cs.blk.months); return `<td class="hw-warm hw-red"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
            if (cs.kind === 'base') { const v = minutesSumBlock(gbMap, cs.blk.months); return `<td class="hw-gray-total"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
            const bt = minutesSumBlock(gMap, cs.blk.months);
            const bp = minutesSumBlock(gbMap, cs.blk.months);
            const d = bt != null && bp != null ? bt - bp : null;
            return `<td class="hw-pink ${d ? 'hw-red' : 'hw-muted'}"><strong>${minutesSigned(d)}</strong></td>`;
          }).join('')}
        </tr>`;
        if (hasBase) {
          sBody += `<tr>
            <td colspan="2"><strong>上期总计</strong></td>
            ${colSpecs.map(cs => {
              if (cs.kind === 'month') return `<td class="hw-gray-total"><strong>${gbMap[cs.key] == null ? '—' : fmt(gbMap[cs.key])}</strong></td>`;
              if (cs.kind === 'total') { const v = minutesSumBlock(gbMap, cs.blk.months); return `<td class="hw-gray-total"><strong>${v == null ? '—' : fmt(v)}</strong></td>`; }
              return `<td class="hw-white"></td>`;
            }).join('')}
          </tr>`;
        }
      }
      const sTable = `<table class="hw-table hw-summary-table">
        <thead><tr>
          <th>品牌</th><th>车型</th>
          ${colSpecs.map(cs => `<th class="${cs.kind === 'base' || cs.kind === 'delta' ? 'hw-th-plain' : ''}">${esc(cs.hdr)}</th>`).join('')}
        </tr></thead>
        <tbody>${sBody}</tbody>
      </table>`;
      slides.push({ body: `<h2 class="hw-title sm">${esc(`${periodShort}预测汇总${suffix}：${tParts}`)}</h2><div class="hw-lead-block">${leadLines.join('')}</div>${sTable}` });
    });
  }

  // Optional Final Slide: Resolutions & Actions
  const hasRes = model.sections.resolutions && model.resolutions.length > 0;
  const hasAct = model.sections.actions && model.actions.length > 0;
  if (hasRes || hasAct) {
    const resHtml = !hasRes ? '' : `<div class="hw-res-box"><h4>会议决议事项</h4><ol>${model.resolutions.slice(0, 12).map((line, i) => `<li><strong class="hw-red">${i + 1}、</strong>${esc(line)}</li>`).join('')}</ol></div>`;
    const actHtml = !hasAct ? '' : `<table class="hw-table"><thead><tr><th style="width:46px;">序号</th><th>问题描述</th><th style="width:92px;">责任人</th><th style="width:92px;">建议完成时间</th></tr></thead><tbody>${model.actions.slice(0, 12).map((a, i) => `<tr><td>${i + 1}</td><td style="text-align:left;">${esc(a.task)}</td><td>${esc(a.owner)}</td><td>${esc(a.due)}</td></tr>`).join('')}</tbody></table>`;
    slides.push({ body: `<h2 class="hw-title">会议决议与遗留问题</h2><p class="hw-lead">${esc(`${model.period} 第 ${model.meetingNo} 次 · ${model.scopeLabel || '全部范围'}`)}</p><div class="hw-ra-grid${hasRes && hasAct ? '' : ' single'}">${resHtml}${actHtml}</div>` });
  }

  const defaultFoot = model.salesThrough ? `销量截至 ${model.salesThrough}` : '';
  return `<div class="minutes-deck" role="region" aria-label="PPT 幻灯片预览（共 ${slides.length} 页）">${slides.map((sl, i) => `
    <section class="minutes-slide" aria-label="第 ${i + 1} 页，共 ${slides.length} 页">
      <div class="slide-canvas">${sl.body}</div>
      <div class="slide-foot"><span>${i + 1}${(sl.foot || defaultFoot) ? `&nbsp;&nbsp;&nbsp;${esc(sl.foot || defaultFoot)}` : ''}</span></div>
    </section>`).join('')}</div>`;
}

// ---------------------------------------------------------------------------
// Markdown / Payload Serialization / Export / Print
// ---------------------------------------------------------------------------

function renderMinutesMarkdown(model) {
  const [line1, line2] = minutesDocTitleLines(model);
  const lines = [`# ${line1} · ${line2}`, ''];
  lines.push(`- 范围：${model.scopeLabel} | 期次：${model.period} 第 ${model.meetingNo} 次 | 日期：${model.meetingDate || '待补填'}`);
  if (model.host) lines.push(`- 召集人：${model.host} | 整理：${model.author || '—'}`);
  lines.push('');
  const flatModels = model.brandRows.flatMap(b => b.models);
  const shortHdrs = minutesShortMonthHeaders(model.periodMonths);
  for (const m of flatModels) {
    lines.push(`## ${model.level === 3 ? m.model : `${m.brand} ${m.model}`}`);
    lines.push(minutesBuildConclusionSentence(m.model, model.periodMonths, m.total, m.baseTotal, m.delta, model.baselineLabel));
    lines.push(`| 车型 | ${shortHdrs.join(' | ')} | 合计 |`);
    lines.push(`| --- | ${shortHdrs.map(() => '---').join(' | ')} | --- |`);
    lines.push(`| ${m.model} | ${model.periodMonths.map(mo => m.monthly[mo] == null ? '—' : fmt(m.monthly[mo])).join(' | ')} | ${m.total == null ? '—' : fmt(m.total)} |`);
    if (model.hasBaseline && model.periodMonths.some(mo => m.baseMonthly[mo] != null)) {
      lines.push(`| 上期 | ${model.periodMonths.map(mo => m.baseMonthly[mo] == null ? '—' : fmt(m.baseMonthly[mo])).join(' | ')} | ${m.baseTotal == null ? '—' : fmt(m.baseTotal)} |`);
    }
    if (Number(model.level) === 3 && model.sections.optionMix && m.optionMix?.length) {
      lines.push('');
      for (const d of m.optionMix) {
        lines.push(`- **${d.dimension}**：${d.items.map(it => `${it.option} ${it.shareText}`).join('、')}`);
      }
    }
    lines.push('');
  }
  if (Number(model.level) === 2 && model.sections.grandTotal) {
    lines.push('## 所有车型销售预测合计');
    lines.push(`| 合计 | ${model.grandMonths.map(v => v == null ? '—' : fmt(v)).join(' | ')} | ${model.grandTotal == null ? '—' : fmt(model.grandTotal)} |`);
    lines.push('');
  }
  if (model.actions.length) {
    lines.push('## 遗留问题');
    lines.push('| 序号 | 问题描述 | 责任人 | 建议完成时间 |');
    lines.push('| --- | --- | --- | --- |');
    model.actions.forEach((a, i) => lines.push(`| ${i + 1} | ${a.task} | ${a.owner} | ${a.due} |`));
  }
  return lines.join('\n');
}

function serializeMinutesPayload(model) {
  return {
    level: Number(model.level) || 2,
    title: model.title || '',
    levelLabel: model.levelLabel,
    period: model.period,
    currentMonth: state?.current_month || model.period,
    meetingNo: model.meetingNo,
    meetingDate: model.meetingDate,
    meetingTime: model.meetingTime || '',
    location: model.location || '',
    attendees: model.attendees || '',
    host: model.host || '',
    author: model.author || '',
    reviewer: model.reviewer || '',
    reportTo: model.reportTo || '',
    mainTo: model.mainTo || '',
    ccTo: model.ccTo ?? '二级计委成员',
    scopeLabel: model.scopeLabel,
    periodMonths: model.periodMonths,
    brandRows: model.brandRows.map(b => ({
      brand: b.brand,
      monthly: b.monthly,
      baseMonthly: b.baseMonthly,
      total: b.total,
      baseTotal: b.baseTotal,
      delta: b.delta,
      models: b.models.map(m => ({
        brand: m.brand,
        model: m.model,
        label: m.label,
        isRoot: m.isRoot !== false,
        monthly: m.monthly,
        baseMonthly: m.baseMonthly,
        lockMonthly: m.lockMonthly || {},
        total: m.total,
        baseTotal: m.baseTotal,
        delta: m.delta,
        peaks: m.peaks || [],
        versions: (m.versions || []).map(v => ({
          version: v.version,
          monthly: v.monthly,
          baseMonthly: v.baseMonthly || {},
          total: v.total,
          delta: v.delta,
        })),
        recentLock: m.recentLock || null,
        latestStock: m.latestStock || null,
        optionMix: Number(model.level) === 3 ? (m.optionMix || []) : [],
        weeklyLockTrend: m.weeklyLockTrend || null,
        stageMilestones: m.stageMilestones || [],
      })),
    })),
    modelCount: model.modelRows.length,
    grandMonths: model.grandMonths,
    grandBaseMonths: model.grandBaseMonths,
    grandTotal: model.grandTotal,
    grandBase: model.grandBase,
    grandDelta: model.grandDelta,
    hasBaseline: model.hasBaseline,
    baselineLabel: model.baselineLabel,
    optionMixBasisLabel: model.optionMixBasisLabel || '',
    lockOverview: model.lockOverview || null,
    resolutions: model.resolutions || [],
    actions: model.actions || [],
    sections: model.sections,
    includeVersions: model.includeVersions,
    salesThrough: model.salesThrough,
    planEndLabel: model.planEndLabel,
    generatedAt: model.generatedAt,
    recordId: model.recordId || '',
    isDraftPreview: Boolean(model.isDraftPreview),
  };
}

async function copyPlainText(text) {
  if (navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* Fallback below. */ }
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
  document.body.appendChild(ta);
  ta.select();
  try { return document.execCommand('copy'); } finally { ta.remove(); }
}

async function exportMinutesOffice(model, format, btn = null, config = null) {
  const label = format === 'pptx' ? '导出 PPT (.pptx)' : '导出 Word (.docx)';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '正在生成…';
  }
  try {
    let exportModel = model;
    if (format === 'pptx' && config) {
      const wait = minutesEnsureTrendDataForModel(model);
      if (wait) {
        await Promise.race([wait, new Promise(r => setTimeout(r, 5000))]);
        exportModel = buildMinutesModel(config);
      }
    }
    const response = await serviceFetch('/api/minutes/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ format, model: serializeMinutesPayload(exportModel) }),
    });
    if (!response.ok) {
      let message = `${format === 'pptx' ? 'PPT' : 'Word'} 导出失败，请重试`;
      try { message = (await response.json()).error || message; } catch { /* ignore */ }
      throw new Error(message);
    }
    const blob = await response.blob();
    const [, line2] = minutesDocTitleLines(exportModel);
    const rawName = format === 'docx' ? line2 : (exportModel.title || `${exportModel.scopeLabel || '鸿蒙智行'}预测审视`);
    const safeName = rawName.replace(/[\\/:*?"<>|\r\n\t]+/g, '_').trim() || (format === 'pptx' ? '一级计委会议纪要' : '计委会议纪要');
    const filename = `${safeName}.${format}`;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    toast(`已导出 ${filename}`);
  } catch (err) {
    toast(err.message || '导出失败', true);
  } finally {
    if (btn && btn.isConnected) {
      btn.disabled = false;
      btn.textContent = label;
    }
  }
}

async function copyRichMinutes(model) {
  const html = renderMinutesDocument(model, { inlineStyles: true });
  const md = renderMinutesMarkdown(model);
  if (navigator.clipboard?.write && typeof ClipboardItem === 'function') {
    try {
      await navigator.clipboard.write([
        new ClipboardItem({
          'text/html': new Blob([html], { type: 'text/html' }),
          'text/plain': new Blob([md], { type: 'text/plain' }),
        }),
      ]);
      toast('已复制正式公文纪要，可直接粘贴至 Word / WeLink');
      return;
    } catch { /* Fallback below. */ }
  }
  const ok = await copyPlainText(md);
  toast(ok ? '当前环境不支持富文本剪贴板，已复制 Markdown' : '复制失败，请使用「导出 HTML」', !ok);
}

function downloadHtmlMinutes(model) {
  const html = renderMinutesDocument(model, { standalone: true });
  const [, line2] = minutesDocTitleLines(model);
  const name = (line2 || '计委会会议纪要').replace(/[\\/:*?"<>|\r\n\t]+/g, '_') + '.html';
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  toast(`已导出 ${name}`);
}

function printMinutes(isPpt = false) {
  document.body.classList.add('printing-minutes');
  if (isPpt) document.body.classList.add('printing-minutes-ppt');
  const cleanup = () => {
    document.body.classList.remove('printing-minutes', 'printing-minutes-ppt');
    window.removeEventListener('afterprint', cleanup);
  };
  window.addEventListener('afterprint', cleanup);
  setTimeout(cleanup, 60000);
  window.print();
}

// ---------------------------------------------------------------------------
// Studio Modal Dialog
// ---------------------------------------------------------------------------

function openMeetingMinutes(options = {}) {
  const isCommittee = options.source === 'committee';
  const draftCommittee = !isCommittee && typeof gridDraft !== 'undefined' ? gridDraft?.committee : null;
  const hasDraftEdits = !isCommittee && typeof gridDraft !== 'undefined' && gridDraft && gridMonthDrafts().size > 0;
  const savedPresetRaw = readBrowserPreference(minutesPresetKey);
  const savedPreset = Object.hasOwn(minutesPresets, savedPresetRaw) ? savedPresetRaw : 'l2-word';

  const pickCommitteeBaseline = preferred => {
    if (!state?.committee?.amounts?.length) return 'none';
    const order = [preferred, 2, 1, 3].filter((v, i, arr) => v >= 1 && v <= 3 && arr.indexOf(v) === i);
    for (const lvl of order) {
      if (state.committee.amounts.some(r => Number(r.level) === lvl)) return `committee:${lvl}`;
    }
    return 'none';
  };

  const brandPool = isCommittee
    ? [...new Set([...(options.calendar?.models?.keys() || [])].map(k => committeeModelInfo(k).brand))].sort(compareBrands)
    : [...new Set(products({ applyFilters: false, includeWenjie: true, includeShangjie: true }).map(p => p.brand))].sort(compareBrands);

  const initialPreset = isCommittee
    ? minutesPresetForLevel(options.detail?.decision?.level)
    : draftCommittee?.level
      ? minutesPresetForLevel(draftCommittee.level)
      : brand
        ? 'l3-word'
        : savedPreset;

  const initialMode = minutesPresets[initialPreset].mode;
  const defaultLevel = isCommittee
    ? Number(options.detail?.decision?.level || minutesPresets[initialPreset].level)
    : draftCommittee?.level
      ? Number(draftCommittee.level)
      : minutesPresets[initialPreset].level;

  const pickSingleBrand = () => {
    if (isCommittee && options.detail?.decision?.brand && brandPool.includes(options.detail.decision.brand)) {
      return `brand:${options.detail.decision.brand}`;
    }
    if (brand && brandPool.includes(brand)) return `brand:${brand}`;
    return brandPool[0] ? `brand:${brandPool[0]}` : 'all';
  };

  const defaultScope = defaultLevel === 2 ? 'all' : (defaultLevel === 3 ? pickSingleBrand() : 'all');
  const defaultBaseline = isCommittee ? 'none' : (hasDraftEdits ? 'draft_baseline' : pickCommitteeBaseline(defaultLevel));
  const defaultPeriod = isCommittee ? (options.detail?.decision?.period || state.current_month) : (draftCommittee?.period || state.current_month);
  const defaultMeetingNo = isCommittee ? (options.detail?.decision?.meeting_no ?? 1) : (draftCommittee?.meeting_no || 1);
  const defaultDate = isCommittee ? (options.detail?.decision?.meeting_date || '') : (draftCommittee?.meeting_date || state?.now?.slice(0, 10) || new Date().toISOString().slice(0, 10));

  const config = {
    source: isCommittee ? 'committee' : 'planning',
    preset: initialPreset,
    mode: initialMode,
    detail: options.detail || null,
    combined: Boolean(options.combined),
    calendar: options.calendar || null,
    title: '',
    level: defaultLevel,
    period: defaultPeriod,
    meetingNo: defaultMeetingNo,
    meetingDate: defaultDate,
    meetingTime: '',
    location: readBrowserPreference(minutesLocationKey) || '',
    attendees: '',
    host: readBrowserPreference(minutesHostKey) || '',
    reviewer: readBrowserPreference(minutesReviewerKey) || '',
    reportTo: readBrowserPreference(minutesReportToKey) || '',
    mainTo: readBrowserPreference(minutesMainToKey) || '',
    ccTo: readBrowserPreference(minutesCcToKey) || '二级计委成员',
    brandScope: defaultScope,
    monthPreset: isCommittee ? 'm6_future' : (range === 'rolling' ? 'm6_future' : 'visible'),
    baseline: defaultBaseline,
    includeVersions: false,
    sections: {
      monthlyTable: true,
      optionMix: true,
      grandTotal: true,
      lockOverview: true,
      modelSlides: true,
      summarySlides: true,
      resolutions: true,
      actions: true,
    },
    resolutionsText: '',
    actionsText: '',
  };

  const years = typeof sopCalendarYears === 'function' ? sopCalendarYears().slice(-3) : [state.current_month.slice(0, 4)];
  const baselineOptions = isCommittee
    ? [['none', '不对比'], ['current_sop', '当前最新SOP']]
    : [
        ...(hasDraftEdits ? [['draft_baseline', '保存前计划（本次改动）']] : []),
        ['committee:1', '上期一级计委'],
        ['committee:2', '上期二级计委'],
        ['committee:3', '上期三级计委'],
        ['none', '不对比'],
      ];
  const monthOptions = isCommittee
    ? [['m6_future', '决议月及后续'], ['visible', '全年完整月份']]
    : [['m6_future', '本月 ~ M+6'], ['next_3', '本月 ~ M+2'], ['visible', '当前页面显示月份'], ...years.map(y => [`year:${y}`, `${y}全年`])];

  openDialog(`<div id="meeting-minutes">
    <div class="minutes-topbar">
      <div class="minutes-topbar-title">
        <h2 id="dialog-title">计委会会议纪要</h2>
        <div class="minutes-mode-switch" role="group" aria-label="纪要类型">
          ${Object.entries(minutesPresets).map(([key, item]) =>
            `<button type="button" data-minutes-preset="${key}" aria-pressed="${config.preset === key}">${item.label}</button>`
          ).join('')}
        </div>
        <span class="minutes-studio-badge">${isCommittee ? '历史决议' : hasDraftEdits ? '含未保存改动' : '实时SOP'}</span>
      </div>
      <div class="minutes-topbar-controls">
        <button type="button" class="button primary small" id="minutes-export-file">${config.mode === 'ppt' ? '导出 PPT (.pptx)' : '导出 Word (.docx)'}</button>
        <button type="button" class="button small" id="minutes-copy-rich">${config.mode === 'ppt' ? '复制摘要' : '复制富文本'}</button>
        <button type="button" class="button small" id="minutes-export-html">导出 HTML</button>
        <button type="button" class="button small" id="minutes-print">打印 / PDF</button>
      </div>
    </div>
    <div class="minutes-body">
      <aside class="minutes-config" aria-label="纪要配置">
        <fieldset class="minutes-fieldset"><legend>会议信息</legend>
          <label class="field">纪要标题（留空自动生成）<input type="text" id="min-title" maxlength="120" placeholder="自动按期次与级别命名"></label>
          <div class="field-row">
            <label class="field">会议级别<select id="min-level"${isCommittee ? ' disabled' : ''}>${[[1, '一级计委'], [2, '二级计委'], [3, '三级计委（二级授权）']].map(([v, l]) => opt(String(v), l, String(config.level))).join('')}</select></label>
            <label class="field">会议次数<input type="number" id="min-no" min="1" step="1" value="${esc(config.meetingNo)}"${isCommittee ? ' disabled' : ''}></label>
          </div>
          <div class="field-row">
            <label class="field">会议期次<input type="month" id="min-period" value="${esc(config.period)}"${isCommittee ? ' disabled' : ''}></label>
            <label class="field">决议日期<input type="date" id="min-date" value="${esc(config.meetingDate)}"></label>
          </div>
          <label class="field">召集人 / 主持人<input type="text" id="min-host" maxlength="60" value="${esc(config.host)}" placeholder="可选"></label>
          <div id="min-word-meta">
            <div class="field-row">
              <label class="field">会议时间<input type="text" id="min-time" maxlength="60" value="${esc(config.meetingTime)}" placeholder="如 2026/7/23 14:30-16:00"></label>
              <label class="field">会议地点<input type="text" id="min-location" maxlength="80" value="${esc(config.location)}" placeholder="如 线上会议"></label>
            </div>
            <label class="field">出席情况<input type="text" id="min-attendees" maxlength="300" value="${esc(config.attendees)}" placeholder="可选，参会人员或部门"></label>
            <label class="field">纪要审核<input type="text" id="min-reviewer" maxlength="60" value="${esc(config.reviewer)}" placeholder="可选"></label>
          </div>
        </fieldset>
        <fieldset class="minutes-fieldset"><legend>数据口径</legend>
          <label class="field">统计范围<select id="min-scope"></select></label>
          <label class="field">覆盖月份<select id="min-months">${monthOptions.map(([v, l]) => opt(v, l, config.monthPreset)).join('')}</select></label>
          <label class="field">对比基准<select id="min-baseline">${baselineOptions.map(([v, l]) => opt(v, l, config.baseline)).join('')}</select></label>
          <div class="minutes-check-list"><label><input type="checkbox" id="min-versions">分月表展开版本明细</label></div>
        </fieldset>
        <fieldset class="minutes-fieldset"><legend>展示章节</legend>
          <div class="minutes-check-list" id="min-sections-list"></div>
        </fieldset>
        <fieldset class="minutes-fieldset" id="min-signoff-box"><legend>公文签发栏</legend>
          <label class="field">报送<input type="text" id="min-report-to" maxlength="100" value="${esc(config.reportTo)}" placeholder="可选"></label>
          <label class="field">主送<input type="text" id="min-main-to" maxlength="200" value="${esc(config.mainTo)}" placeholder="可选"></label>
          <label class="field">抄送<input type="text" id="min-cc-to" maxlength="150" value="${esc(config.ccTo)}"></label>
        </fieldset>
        <fieldset class="minutes-fieldset"><legend>决议与遗留问题</legend>
          <label class="field">补充决议事项<textarea id="min-resolutions" placeholder="每行一条（可选）"></textarea></label>
          <label class="field">遗留问题 / 待办<textarea id="min-actions" placeholder="每行一条，格式：问题描述 | 责任人 | 建议完成时间"></textarea><span class="field-hint">支持用竖线「|」或制表符分隔责任人与时间。</span></label>
        </fieldset>
      </aside>
      <div class="minutes-stage" id="minutes-preview" aria-label="纪要预览"></div>
    </div>
  </div>`);

  const root = $('#meeting-minutes');
  const preview = $('#minutes-preview', root);
  const exportBtn = $('#minutes-export-file', root);
  const copyBtn = $('#minutes-copy-rich', root);
  const scopeSelect = $('#min-scope', root);
  const secList = $('#min-sections-list', root);
  const wordMeta = $('#min-word-meta', root);
  const signoffBox = $('#min-signoff-box', root);
  let latestModel = null;

  const syncScopeOptions = () => {
    if (config.level === 2 && config.mode === 'word') {
      config.brandScope = 'all';
      scopeSelect.innerHTML = opt('all', '鸿蒙智行全部品牌（二级不分品牌）', 'all');
      scopeSelect.disabled = true;
      return;
    }
    if (config.level === 3 && config.mode === 'word') {
      if (!config.brandScope.startsWith('brand:') || !brandPool.includes(config.brandScope.slice(6))) {
        config.brandScope = pickSingleBrand();
      }
      scopeSelect.innerHTML = brandPool.map(b => opt(`brand:${b}`, `仅 ${b}`, config.brandScope)).join('');
      scopeSelect.disabled = brandPool.length <= 1;
      return;
    }
    const opts = isCommittee
      ? [['all', '本次决议全部品牌'], ...brandPool.map(b => [`brand:${b}`, `仅 ${b}`])]
      : [['all', '鸿蒙智行全部品牌'], ['current', '当前页面筛选'], ...brandPool.map(b => [`brand:${b}`, `仅 ${b}`])];
    scopeSelect.innerHTML = opts.map(([v, l]) => opt(v, l, config.brandScope)).join('');
    scopeSelect.disabled = false;
  };

  const syncSectionCheckboxes = () => {
    let items;
    if (config.mode === 'ppt') {
      items = [
        ['lockOverview', '锁单及计划趋势总览'],
        ['modelSlides', '分车型销售预测审视页'],
        ['summarySlides', '分品牌预测汇总页'],
      ];
    } else if (config.level === 3) {
      items = [
        ['monthlyTable', '各车型销售预测审视'],
        ['optionMix', '选配比例审视（自动读取锁单选配表）'],
        ['actions', '遗留问题'],
      ];
    } else {
      items = [
        ['monthlyTable', '各车型销售预测审视'],
        ['grandTotal', '所有车型销售预测合计'],
        ['actions', '遗留问题'],
      ];
    }
    secList.innerHTML = items.map(([k, l]) => `<label><input type="checkbox" data-min-sec="${k}"${config.sections[k] !== false ? ' checked' : ''}>${l}</label>`).join('');
    $$('[data-min-sec]', secList).forEach(box => {
      box.onchange = () => { config.sections[box.dataset.minSec] = box.checked; render(); };
    });
  };

  const syncVisibility = () => {
    const isWord = config.mode === 'word';
    wordMeta.hidden = !isWord;
    signoffBox.hidden = !isWord;
    exportBtn.textContent = isWord ? '导出 Word (.docx)' : '导出 PPT (.pptx)';
    copyBtn.textContent = isWord ? '复制富文本' : '复制摘要';
    syncScopeOptions();
    syncSectionCheckboxes();
  };

  const syncPresetButtons = () => {
    $$('[data-minutes-preset]', root).forEach(other =>
      other.setAttribute('aria-pressed', String(other.dataset.minutesPreset === config.preset))
    );
  };

  const render = () => {
    latestModel = buildMinutesModel(config);
    if (!root.isConnected) return;
    preview.innerHTML = config.mode === 'ppt' ? renderMinutesDeck(latestModel) : renderMinutesDocument(latestModel);
    if (config.mode === 'word' && config.level === 3 && config.sections.optionMix !== false) {
      minutesEnsureOptionMix(() => { if (root.isConnected) render(); });
    }
    if (config.mode === 'ppt') {
      minutesEnsureTrendDataForModel(latestModel, () => {
        if (root.isConnected && config.mode === 'ppt') {
          latestModel = buildMinutesModel(config);
          preview.innerHTML = renderMinutesDeck(latestModel);
        }
      });
    }
  };

  $$('[data-minutes-preset]', root).forEach(btn => {
    btn.onclick = () => {
      const key = btn.dataset.minutesPreset;
      const spec = minutesPresets[key];
      if (!spec || key === config.preset) return;
      config.preset = key;
      config.mode = spec.mode;
      config.level = spec.level;
      writeBrowserPreference(minutesPresetKey, key);
      syncPresetButtons();
      if (!isCommittee) {
        $('#min-level', root).value = String(config.level);
        if (!hasDraftEdits && state?.committee?.amounts?.some(r => Number(r.level) === spec.level)) {
          config.baseline = `committee:${spec.level}`;
          $('#min-baseline', root).value = config.baseline;
        }
      }
      if (config.level === 2) config.brandScope = 'all';
      else if (config.level === 3) config.brandScope = pickSingleBrand();
      else config.brandScope = 'all';
      syncVisibility();
      render();
      preview.scrollTop = 0;
    };
  });

  $('#min-title', root).oninput = e => { config.title = e.target.value; render(); };
  $('#min-level', root).onchange = e => {
    const lvl = Number(e.target.value);
    config.level = lvl;
    if ([1, 2, 3].includes(lvl)) {
      const key = minutesPresetForLevel(lvl);
      config.preset = key;
      config.mode = minutesPresets[key].mode;
      syncPresetButtons();
      if (lvl === 2) config.brandScope = 'all';
      else if (lvl === 3) config.brandScope = pickSingleBrand();
    }
    syncVisibility();
    render();
  };
  $('#min-no', root).oninput = e => { const n = Number(e.target.value); config.meetingNo = n >= 1 ? Math.floor(n) : 1; render(); };
  $('#min-period', root).onchange = e => { config.period = e.target.value || state.current_month; render(); };
  $('#min-date', root).onchange = e => { config.meetingDate = e.target.value; render(); };
  $('#min-time', root).oninput = e => { config.meetingTime = e.target.value; render(); };
  $('#min-location', root).oninput = e => { config.location = e.target.value; writeBrowserPreference(minutesLocationKey, config.location); render(); };
  $('#min-attendees', root).oninput = e => { config.attendees = e.target.value; render(); };
  $('#min-host', root).oninput = e => { config.host = e.target.value; writeBrowserPreference(minutesHostKey, config.host); render(); };
  $('#min-reviewer', root).oninput = e => { config.reviewer = e.target.value; writeBrowserPreference(minutesReviewerKey, config.reviewer); render(); };
  $('#min-report-to', root).oninput = e => { config.reportTo = e.target.value; writeBrowserPreference(minutesReportToKey, config.reportTo); render(); };
  $('#min-main-to', root).oninput = e => { config.mainTo = e.target.value; writeBrowserPreference(minutesMainToKey, config.mainTo); render(); };
  $('#min-cc-to', root).oninput = e => { config.ccTo = e.target.value; writeBrowserPreference(minutesCcToKey, config.ccTo); render(); };
  scopeSelect.onchange = e => { config.brandScope = e.target.value; render(); };
  $('#min-months', root).onchange = e => { config.monthPreset = e.target.value; render(); };
  $('#min-baseline', root).onchange = e => { config.baseline = e.target.value; render(); };
  $('#min-versions', root).onchange = e => { config.includeVersions = e.target.checked; render(); };
  $('#min-resolutions', root).oninput = e => { config.resolutionsText = e.target.value; render(); };
  $('#min-actions', root).oninput = e => { config.actionsText = e.target.value; render(); };

  exportBtn.onclick = () => exportMinutesOffice(latestModel, config.mode === 'ppt' ? 'pptx' : 'docx', exportBtn, config);
  copyBtn.onclick = async () => {
    if (config.mode === 'ppt') {
      const ok = await copyPlainText(renderMinutesMarkdown(latestModel));
      toast(ok ? '已复制 PPT 纪要摘要（Markdown）' : '复制失败，请使用「导出 PPT (.pptx)」', !ok);
    } else {
      await copyRichMinutes(latestModel);
    }
  };
  $('#minutes-export-html', root).onclick = () => downloadHtmlMinutes(latestModel);
  $('#minutes-print', root).onclick = () => printMinutes(config.mode === 'ppt');

  syncVisibility();
  render();
}
