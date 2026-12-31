// 计委会纪要工作台：基于当前 SOP 计划或历史计委决议一键生成美观纪要，支持富文本/Markdown/HTML/打印导出。
const minutesThemeKey = 'sop-minutes-theme';
const minutesHostKey = 'sop-minutes-host';
const minutesPresetKey = 'sop-minutes-preset';
const minutesPresets = {
  'l1-ppt': { mode: 'ppt', level: 1, label: '一级计委 · PPT' },
  'l2-word': { mode: 'word', level: 2, label: '二级计委 · Word' },
  'l3-word': { mode: 'word', level: 3, label: '三级计委 · Word' },
};
function minutesPresetForLevel(level) {
  const num = Number(level);
  if (num === 1) return 'l1-ppt';
  if (num === 3) return 'l3-word';
  return 'l2-word';
}

function minutesSigned(value) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value === 0) return '0';
  return (value > 0 ? '+' : '') + fmt(value);
}

function minutesPct(delta, base) {
  if (delta == null || base == null || base === 0) return null;
  const value = (delta * 100) / base;
  return `${value > 0 ? '+' : ''}${value.toFixed(1)}%`;
}

function minutesTone(delta) {
  if (delta == null || delta === 0) return 'flat';
  return delta > 0 ? 'up' : 'down';
}

function minutesMonthLabel(month) {
  return /^\d{4}-\d{2}$/.test(month || '') ? `${month.slice(0, 4)}.${month.slice(5)}` : String(month || '');
}

function minutesMonthRangeText(months) {
  if (!months.length) return '无';
  return months.length === 1
    ? minutesMonthLabel(months[0])
    : `${minutesMonthLabel(months[0])} — ${minutesMonthLabel(months.at(-1))}（${months.length}个月）`;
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
        owner: parts[1] || '—',
        due: parts[2] || '—',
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

function minutesScopeLabel(brandScope, brandList) {
  if (brandScope === 'all') return '全部品牌';
  if (brandScope && brandScope.startsWith('brand:')) return brandScope.slice(6);
  if (brandList.length === 1) return brandList[0];
  if (brand) return brand;
  const suffix = excludedBrandNote(showWenjie, showShangjie);
  return showWenjie && showShangjie ? '鸿蒙智行全部品牌' : `当前筛选${suffix}`;
}

function minutesBrandFilter(brandScope, ps) {
  if (brandScope === 'all') {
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
  // Default: current month through M+6 (7 months)
  const list = Array.from({ length: 7 }, (_, i) => shift(current, i)).filter(m => !state?.plan_end || m <= state.plan_end);
  return list.filter(m => available.has(m)).length ? list.filter(m => available.has(m)) : list;
}

function minutesBaselineLabel(baseline, source = 'planning') {
  if (baseline === 'draft_baseline') return '保存前计划';
  if (baseline === 'current_sop') return '当前最新SOP';
  if (typeof baseline === 'string' && baseline.startsWith('committee:')) {
    const lvl = Number(baseline.slice(10));
    return `上期${committeeLevels[lvl] || '计委'}`;
  }
  return source === 'committee' ? '' : '';
}

function minutesBuildHighlights({
  months: periodMonths,
  brandRows,
  modelRows,
  grandTotal,
  grandBase,
  grandDelta,
  hasBaseline,
  baselineLabel,
  missingModels,
  pendingModels,
  upCount,
  downCount,
  flatCount,
  topChanges,
}) {
  const items = [];
  const totalText = grandTotal == null ? '暂无数据' : `${fmt(grandTotal)} 辆`;
  let overview = `覆盖 ${minutesMonthRangeText(periodMonths)}，共 ${brandRows.length} 个品牌、${modelRows.length} 款车型，SOP 计划合计 ${totalText}`;
  if (hasBaseline && grandDelta != null) {
    const pctText = minutesPct(grandDelta, grandBase);
    const dir = grandDelta > 0 ? '净增' : grandDelta < 0 ? '净减' : '持平';
    overview += `；较${baselineLabel}${grandDelta === 0 ? '持平' : `${dir} ${fmt(Math.abs(grandDelta))} 辆${pctText ? `（${pctText}）` : ''}`}（上调 ${upCount} 款 / 下调 ${downCount} 款 / 持平 ${flatCount} 款）`;
  }
  items.push({ tag: '总体盘子', text: overview + '。', warn: false });

  if (brandRows.length) {
    const ranked = [...brandRows]
      .filter(b => b.total != null)
      .sort((a, b) => (b.total ?? -1) - (a.total ?? -1));
    if (ranked.length) {
      const denom = grandTotal && grandTotal > 0 ? grandTotal : ranked.reduce((s, b) => s + (b.total || 0), 0);
      const parts = ranked.slice(0, 4).map(b => {
        const share = denom > 0 ? `（${((b.total * 100) / denom).toFixed(1)}%）` : '';
        const diff = hasBaseline && b.delta != null && b.delta !== 0 ? `，较基准 ${minutesSigned(b.delta)}` : '';
        return `${b.brand} ${fmt(b.total)} 辆${share}${diff}`;
      });
      items.push({ tag: '品牌结构', text: parts.join('；') + (ranked.length > 4 ? ' 等。' : '。'), warn: false });
    }
  }

  if (hasBaseline && topChanges.length) {
    const maxUp = [...topChanges].filter(m => m.delta > 0).sort((a, b) => b.delta - a.delta)[0];
    const maxDown = [...topChanges].filter(m => m.delta < 0).sort((a, b) => a.delta - b.delta)[0];
    const sentences = [];
    if (maxUp) {
      const peak = maxUp.peaks.slice(0, 2).map(p => `${minutesMonthLabel(p.month)} ${minutesSigned(p.delta)}`).join('、');
      sentences.push(`净增最大为 ${maxUp.label}（${minutesSigned(maxUp.delta)} 辆${peak ? `，主要在 ${peak}` : ''}）`);
    }
    if (maxDown) {
      const peak = maxDown.peaks.slice(0, 2).map(p => `${minutesMonthLabel(p.month)} ${minutesSigned(p.delta)}`).join('、');
      sentences.push(`净减最大为 ${maxDown.label}（${minutesSigned(maxDown.delta)} 辆${peak ? `，主要在 ${peak}` : ''}）`);
    }
    if (sentences.length) items.push({ tag: '重点调量', text: sentences.join('；') + '。', warn: false });
  }

  const alerts = [];
  if (missingModels > 0) alerts.push(`${missingModels} 款车型在所选开放月份内存在未填写计划`);
  if (pendingModels > 0) alerts.push(`${pendingModels} 款车型在历史月含待确认入库量（未结算）`);
  if (alerts.length) {
    items.push({ tag: '关注提示', text: alerts.join('；') + '，建议会后及时核对补齐。', warn: true });
  }
  return items;
}

function minutesFinalizeModel(base) {
  const { brandRows, modelRows, periodMonths, hasBaseline, baselineLabel } = base;
  const grandMonths = periodMonths.map(m => minutesSumKnown(brandRows.map(b => b.monthly[m])));
  const grandBaseMonths = periodMonths.map(m => minutesSumKnown(brandRows.map(b => b.baseMonthly[m])));
  const grandTotal = minutesSumKnown(brandRows.map(b => b.total));
  const grandBase = minutesSumKnown(brandRows.map(b => b.baseTotal));
  const grandDelta = hasBaseline && grandTotal != null && grandBase != null ? grandTotal - grandBase : null;

  let upCount = 0;
  let downCount = 0;
  let flatCount = 0;
  const topChanges = [];
  for (const row of modelRows) {
    if (!hasBaseline) continue;
    if (row.delta != null) {
      if (row.delta > 0) upCount++;
      else if (row.delta < 0) downCount++;
      else flatCount++;
    }
    if ((row.delta != null && row.delta !== 0) || row.absMonthlyChange > 0) {
      topChanges.push(row);
    }
  }
  topChanges.sort((a, b) => Math.abs(b.delta || 0) - Math.abs(a.delta || 0) || b.absMonthlyChange - a.absMonthlyChange);

  const highlights = minutesBuildHighlights({
    months: periodMonths,
    brandRows,
    modelRows,
    grandTotal,
    grandBase,
    grandDelta,
    hasBaseline,
    baselineLabel,
    missingModels: base.missingModels || 0,
    pendingModels: base.pendingModels || 0,
    upCount,
    downCount,
    flatCount,
    topChanges,
  });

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
    upCount,
    downCount,
    flatCount,
    topChanges,
    highlights,
    salesThrough,
    planEndLabel: state?.plan_end ? minutesMonthLabel(state.plan_end) : '',
    generatedAt,
  };
}

function minutesBuildFromPlanning(config) {
  const brandScope = config.brandScope || 'current';
  const ps = minutesBrandFilter(brandScope, products());
  const periodMonths = minutesResolveMonths(config.monthPreset || 'm6_future');
  const drafts = typeof gridDraft !== 'undefined' && gridDraft ? gridMonthDrafts() : null;
  const baseline = config.baseline || 'none';
  const committeeLevel = baseline.startsWith('committee:') ? Number(baseline.slice(10)) : 0;
  const hasBaseline = baseline === 'draft_baseline' || (committeeLevel >= 1 && committeeLevel <= 3);
  const baselineLabel = minutesBaselineLabel(baseline, 'planning');

  const orderedBrands = [...new Set([...brands, ...ps.map(p => p.brand)])];
  const brandRows = [];
  const modelRows = [];
  let missingModels = 0;
  let pendingModels = 0;

  for (const b of orderedBrands) {
    const bp = ps.filter(p => p.brand === b);
    if (!bp.length) continue;
    const bModels = [];
    for (const mName of [...new Set(bp.map(p => p.model))]) {
      const mp = bp.filter(p => p.model === mName);
      const groupKey = `${b}|${mName}`;
      const monthly = {};
      const baseMonthly = {};
      const monthDeltas = [];
      let absMonthlyChange = 0;
      let hasMissing = false;
      let hasPending = false;
      for (const month of periodMonths) {
        const draft = drafts?.get(month) || null;
        const q = displayedSop(mp, month, true, draft);
        const val = q.value;
        monthly[month] = val;
        if (month >= state.current_month && isPlanMonthOpen(month) && val == null && mp.some(p => canEditProduct(p, month))) {
          hasMissing = true;
        }
        if (month < state.current_month && pendingReceiptSummary(mp, month, true).pending) {
          hasPending = true;
        }
        let baseVal = null;
        if (baseline === 'draft_baseline') {
          baseVal = displayedSop(mp, month, true, null).value;
        } else if (committeeLevel) {
          baseVal = minutesCommitteeValue(committeeLevel, groupKey, month);
        }
        baseMonthly[month] = baseVal;
        if (hasBaseline && val != null && baseVal != null && val !== baseVal) {
          const d = val - baseVal;
          monthDeltas.push({ month, delta: d, abs: Math.abs(d) });
          absMonthlyChange += Math.abs(d);
        }
      }
      if (hasMissing) missingModels++;
      if (hasPending) pendingModels++;
      const total = minutesSumKnown(periodMonths.map(m => monthly[m]));
      const baseTotal = minutesSumKnown(periodMonths.map(m => baseMonthly[m]));
      const delta = hasBaseline && total != null && baseTotal != null ? total - baseTotal : null;
      const peaks = monthDeltas.sort((a, b) => b.abs - a.abs).slice(0, 3);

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

      const row = {
        brand: b,
        model: mName,
        label: `${b} ${mName}`,
        modelKey: groupKey,
        monthly,
        baseMonthly,
        total,
        baseTotal,
        delta,
        peaks,
        absMonthlyChange,
        versions,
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

  // Latest lock-order reference for KPI 4
  const lockCandidates = [state.current_month, shift(state.current_month, -1), shift(state.current_month, -2)];
  let lockRef = null;
  for (const m of lockCandidates) {
    const total = sumSales(ps, m, salesIndex, true);
    const val = total.value != null ? total.value : sumSales(ps, m, salesIndex, false).value;
    if (val != null) {
      lockRef = { month: m, value: val };
      break;
    }
  }

  const mode = config.mode === 'word' ? 'word' : 'ppt';
  const effectiveLevel = config.level ?? (mode === 'word' ? 3 : 1);
  const levelBrand = brandScope.startsWith('brand:') ? brandScope.slice(6) : (brandRows.length === 1 ? brandRows[0].brand : '');
  const levelLabel = minutesLevelName(effectiveLevel, levelBrand);
  return minutesFinalizeModel({
    source: 'planning',
    mode,
    theme: config.theme === 'redhead' ? 'redhead' : 'executive',
    level: effectiveLevel,
    levelLabel,
    title: (config.title || '').trim() || `${minutesMonthLabel(config.period || state.current_month)} ${levelLabel}会议纪要`,
    period: config.period || state.current_month,
    meetingNo: config.meetingNo || 1,
    meetingDate: config.meetingDate || (state?.now?.slice(0, 10) || ''),
    host: (config.host || '').trim(),
    scopeLabel: minutesScopeLabel(brandScope, brandRows.map(b => b.brand)),
    periodMonths,
    brandRows,
    modelRows,
    hasBaseline,
    baselineLabel,
    missingModels,
    pendingModels,
    lockRef,
    sections: {
      kpis: config.sections?.kpis !== false,
      highlights: config.sections?.highlights !== false,
      brandSummary: config.sections?.brandSummary !== false,
      topChanges: config.sections?.topChanges !== false,
      monthlyTable: config.sections?.monthlyTable !== false,
      resolutions: config.sections?.resolutions !== false,
      actions: config.sections?.actions !== false,
    },
    includeVersions: Boolean(config.includeVersions),
    resolutions: minutesParseLines(config.resolutionsText),
    actions: minutesParseActions(config.actionsText),
    author: access?.user || owner || '',
    isDraftPreview: Boolean(drafts && drafts.size),
  });
}

function minutesBuildFromCommittee(config) {
  const detail = config.detail || {};
  const decision = detail.decision || {};
  const combined = Boolean(config.combined);
  const calendar = config.calendar || { models: new Map(), months: [], columns: [] };
  const monthsHeld = decision.meeting_date ? decision.meeting_date.slice(0, 7) : decision.period;
  const rawMonths = (calendar.months || []).filter(m => !monthsHeld || m >= monthsHeld);
  const periodMonths = config.monthPreset === 'visible' && calendar.months?.length
    ? [...calendar.months]
    : (rawMonths.length ? rawMonths : [...(calendar.months || [])]);
  const baseline = config.baseline || 'none';
  const hasBaseline = baseline === 'current_sop';
  const baselineLabel = minutesBaselineLabel(baseline, 'committee');

  const brandFilter = config.brandScope && config.brandScope.startsWith('brand:') ? config.brandScope.slice(6) : '';
  const summaryModels = detail.summary_models || {};
  const allCalModels = calendar.models || new Map();
  const contributions = typeof archiveContributions === 'function'
    ? archiveContributions(allCalModels, summaryModels)
    : new Map();
  // Map of modelKey -> per-month counted cells from archiveContributions (zero parent/member double counting).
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
    const monthDeltas = [];
    let absMonthlyChange = 0;

    // Live products matching this modelKey for optional comparison with current SOP
    const liveMatches = hasBaseline ? allLiveProducts.filter(p => modelGroupKey(p) === mKey) : [];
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
      if (hasBaseline && val != null && baseVal != null && val !== baseVal) {
        const d = val - baseVal;
        monthDeltas.push({ month, delta: d, abs: Math.abs(d) });
        absMonthlyChange += Math.abs(d);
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

    if (!modelMap.has(info.brand)) modelMap.set(info.brand, []);
    modelMap.get(info.brand).push({
      brand: info.brand,
      model: displayModel,
      label: info.name,
      modelKey: mKey,
      isRoot: !hasParentInCal,
      monthly,
      countedMonthly,
      baseMonthly,
      countedBaseMonthly,
      total,
      baseTotal,
      delta: hasBaseline && total != null && baseTotal != null ? total - baseTotal : null,
      peaks: monthDeltas.sort((a, b) => b.abs - a.abs).slice(0, 3),
      absMonthlyChange,
      versions,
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

  const level = decision.level || (config.mode === 'ppt' ? 1 : 2);
  const mode = config.mode === 'word' ? 'word' : config.mode === 'ppt' ? 'ppt' : (Number(level) === 1 ? 'ppt' : 'word');
  const brandName = decision.brand || '';
  return minutesFinalizeModel({
    source: 'committee',
    mode,
    theme: config.theme === 'redhead' ? 'redhead' : 'executive',
    level,
    levelLabel: minutesLevelName(level, brandName),
    title: (config.title || '').trim() || `${committeeBatchTitle(decision)} 会议纪要`,
    period: decision.period || state.current_month,
    meetingNo: decision.meeting_no ?? 1,
    meetingDate: config.meetingDate || decision.meeting_date || '',
    host: (config.host || '').trim(),
    scopeLabel: brandFilter || committeeScopeName(decision),
    periodMonths,
    brandRows,
    modelRows,
    hasBaseline,
    baselineLabel,
    missingModels: 0,
    pendingModels: 0,
    lockRef: null,
    sections: {
      kpis: config.sections?.kpis !== false,
      highlights: config.sections?.highlights !== false,
      brandSummary: config.sections?.brandSummary !== false,
      topChanges: config.sections?.topChanges !== false,
      monthlyTable: config.sections?.monthlyTable !== false,
      resolutions: config.sections?.resolutions !== false,
      actions: config.sections?.actions !== false,
    },
    includeVersions: Boolean(config.includeVersions),
    resolutions: minutesParseLines(config.resolutionsText),
    actions: minutesParseActions(config.actionsText),
    author: access?.user || decision.owner || '',
    recordId: combined ? '' : `#${decision.id}`,
    isDraftPreview: false,
  });
}

function buildMinutesModel(config = {}) {
  return config.source === 'committee' ? minutesBuildFromCommittee(config) : minutesBuildFromPlanning(config);
}

function minutesPalette(theme) {
  if (theme === 'redhead') {
    return {
      isRed: true,
      accent: '#b42323',
      lead: '#17458f',
      titleColor: '#b42323',
      headerBg: '#f2f4f7',
      headerText: '#243041',
      brandBg: '#f3f5f8',
      totalBg: '#e8ecf2',
      barColor: '#17458f',
      kpiBg: '#f6f7f9',
      kpiBorder: '#dfe3e8',
      highlightBg: '#f5f7fa',
      highlightBorder: '#dce2ea',
      highlightAccent: '#17458f',
      metaBg: '#f6f7f9',
      border: '#d6dbe3',
      tagBg: '#e6ecf5',
      tagText: '#17458f',
    };
  }
  return {
    isRed: false,
    accent: '#2859f5',
    lead: '#13346b',
    titleColor: '#0f2447',
    headerBg: '#eef4fc',
    headerText: '#1e3a63',
    brandBg: '#edf4fd',
    totalBg: '#e1ecfa',
    barColor: '#2859f5',
    kpiBg: '#fbfdff',
    kpiBorder: '#dce5f2',
    highlightBg: '#f8faff',
    highlightBorder: '#dce6f8',
    highlightAccent: '#2859f5',
    metaBg: '#f4f7fc',
    border: '#dce5f2',
    tagBg: '#e6eeff',
    tagText: '#1e46b8',
  };
}

function renderMinutesBodyInline(model) {
  const p = minutesPalette(model.theme);
  const deltaColor = d => (d == null || d === 0 ? '#64748b' : d > 0 ? '#14764a' : '#b42323');
  const deltaBg = d => (d == null || d === 0 ? '#eef2f6' : d > 0 ? '#e8f7ef' : '#fdeeed');
  const font = p.isRed
    ? '"Microsoft YaHei","PingFang SC",sans-serif'
    : '"Microsoft YaHei UI","Microsoft YaHei","PingFang SC","Segoe UI",sans-serif';

  let secNo = 0;
  const secTitle = (title, note = '') => {
    secNo++;
    const num = String(secNo).padStart(2, '0');
    return `<div style="margin:22px 0 10px;padding-bottom:6px;border-bottom:1px solid ${p.border};font-size:14px;font-weight:700;color:${p.titleColor};">
      <span style="display:inline-block;padding:1px 6px;margin-right:7px;border-radius:${p.isRed ? '2px' : '4px'};background:${p.isRed ? p.accent : p.lead};color:#ffffff;font-size:11px;">${num}</span>${esc(title)}${note ? `<span style="float:right;font-size:11.5px;font-weight:400;color:#6b7a90;">${esc(note)}</span>` : ''}
    </div>`;
  };

  const thStyle = `padding:7px 9px;background:${p.headerBg};color:${p.headerText};font-weight:700;border:1px solid ${p.border};text-align:left;white-space:nowrap;`;
  const thNum = thStyle + 'text-align:right;';
  const tdBase = `padding:7px 9px;border:1px solid ${p.border};font-size:12px;color:#1c2a3f;`;
  const tdNum = tdBase + 'text-align:right;white-space:nowrap;';

  const kpiCards = [];
  kpiCards.push({
    label: 'SOP计划总量',
    value: model.grandTotal == null ? '—' : fmt(model.grandTotal),
    unit: model.grandTotal == null ? '' : '辆',
    pill: model.hasBaseline && model.grandDelta != null ? `${minutesSigned(model.grandDelta)} 辆` : '',
    pillColor: deltaColor(model.grandDelta),
    pillBg: deltaBg(model.grandDelta),
    sub: model.hasBaseline && model.grandDelta != null ? (minutesPct(model.grandDelta, model.grandBase) || `较${model.baselineLabel}`) : `${model.periodMonths.length}个月合计`,
  });
  kpiCards.push({
    label: '覆盖车型 / 品牌',
    value: `${model.modelRows.length}`,
    unit: `款 / ${model.brandRows.length} 品牌`,
    pill: '',
    sub: model.missingModels > 0 ? `${model.missingModels} 款待补填` : '计划覆盖完整',
  });
  if (model.hasBaseline) {
    kpiCards.push({
      label: `较${model.baselineLabel}`,
      value: model.grandDelta == null ? '—' : minutesSigned(model.grandDelta),
      unit: model.grandDelta == null ? '' : '辆',
      pill: `${model.upCount}↑ ${model.downCount}↓`,
      pillColor: '#1e3a63',
      pillBg: '#eef2f7',
      sub: `持平 ${model.flatCount} 款`,
    });
  } else {
    const avg = model.grandTotal != null && model.periodMonths.length ? Math.round(model.grandTotal / model.periodMonths.length) : null;
    kpiCards.push({
      label: '月均计划量',
      value: avg == null ? '—' : fmt(avg),
      unit: avg == null ? '' : '辆/月',
      pill: '',
      sub: `${minutesMonthLabel(model.periodMonths[0] || '')} 起`,
    });
  }
  if (model.lockRef) {
    kpiCards.push({
      label: '最新月交车锁单',
      value: fmt(model.lockRef.value),
      unit: '辆',
      pill: minutesMonthLabel(model.lockRef.month),
      pillColor: '#1e46b8',
      pillBg: '#edf2ff',
      sub: '来源锁单参考',
    });
  } else {
    kpiCards.push({
      label: '重点调量车型',
      value: `${model.topChanges.length}`,
      unit: '款',
      pill: '',
      sub: model.recordId ? `档案 ${model.recordId}` : '本次决议范围',
    });
  }

  let html = `<div style="max-width:840px;margin:0 auto;background:#ffffff;border:1px solid ${p.border};border-radius:${p.isRed ? '2px' : '10px'};overflow:hidden;font-family:${font};color:#1c2a3f;font-size:13px;line-height:1.55;">`;
  if (!p.isRed) {
    html += `<div style="height:5px;background:${p.accent};"></div>`;
  }
  html += `<div style="padding:28px 34px 24px;">`;

  // Header
  html += `<div style="padding-bottom:14px;border-bottom:${p.isRed ? `2.5px solid ${p.accent}` : `1px solid ${p.border}`};${p.isRed ? 'text-align:center;' : ''}">`;
  html += `<div style="font-size:11.5px;color:${p.isRed ? p.accent : '#1e46b8'};font-weight:700;margin-bottom:6px;">${esc(model.levelLabel)}${model.isDraftPreview ? ' · 维护预览稿' : ''}</div>`;
  html += `<h1 style="margin:0;font-size:22px;font-weight:700;color:${p.titleColor};line-height:1.3;">${esc(model.title)}</h1>`;
  html += `<p style="margin:5px 0 0;font-size:12.5px;color:#53647c;">${esc(model.scopeLabel)} · 周期 ${esc(minutesMonthRangeText(model.periodMonths))}</p>`;
  html += `</div>`;

  // Metadata table
  html += `<table role="presentation" style="width:100%;border-collapse:collapse;margin-top:12px;background:${p.metaBg};border:1px solid ${p.border};">
    <tr>
      <td style="padding:8px 12px;font-size:12px;width:25%;"><span style="color:#6b7a90;display:block;font-size:11px;">决议日期</span><strong>${esc(model.meetingDate || '待补填')}</strong></td>
      <td style="padding:8px 12px;font-size:12px;width:25%;"><span style="color:#6b7a90;display:block;font-size:11px;">会议期次</span><strong>${esc(model.period)} 第 ${esc(model.meetingNo)} 次</strong></td>
      <td style="padding:8px 12px;font-size:12px;width:25%;"><span style="color:#6b7a90;display:block;font-size:11px;">主持人 / 召集</span><strong>${esc(model.host || '—')}</strong></td>
      <td style="padding:8px 12px;font-size:12px;width:25%;"><span style="color:#6b7a90;display:block;font-size:11px;">纪要整理</span><strong>${esc(model.author || '—')}</strong></td>
    </tr>
  </table>`;

  // KPI Table (4 columns safe in Outlook/Word/WeLink)
  if (model.sections.kpis) {
    html += `<table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:16px -8px 0;"><tr>`;
    for (const k of kpiCards) {
      html += `<td style="width:25%;vertical-align:top;background:${p.kpiBg};border:1px solid ${p.kpiBorder};${p.isRed ? `border-top:2.5px solid ${p.accent};` : ''}padding:11px 12px;border-radius:${p.isRed ? '2px' : '8px'};">
        <div style="font-size:11.5px;color:#5d6f87;font-weight:600;">${esc(k.label)}</div>
        <div style="font-size:20px;font-weight:700;color:${p.titleColor};margin:3px 0;">${esc(k.value)} <span style="font-size:11.5px;font-weight:500;color:#64748b;">${esc(k.unit)}</span></div>
        <div style="font-size:11px;color:#64748b;">${k.pill ? `<span style="display:inline-block;padding:1px 6px;margin-right:4px;border-radius:999px;background:${k.pillBg};color:${k.pillColor};font-weight:600;">${esc(k.pill)}</span>` : ''}${esc(k.sub || '')}</div>
      </td>`;
    }
    html += `</tr></table>`;
  }

  // Highlights
  if (model.sections.highlights && model.highlights.length) {
    html += `<div style="margin-top:16px;padding:12px 15px;background:${p.highlightBg};border:1px solid ${p.highlightBorder};border-left:3.5px solid ${p.highlightAccent};border-radius:${p.isRed ? '2px' : '6px'};">
      <div style="font-size:12.5px;font-weight:700;color:${p.highlightAccent};margin-bottom:6px;">核心结论速览</div>`;
    for (const item of model.highlights) {
      const tb = item.warn ? '#fff3d6' : p.tagBg;
      const tc = item.warn ? '#8a5607' : p.tagText;
      html += `<div style="font-size:12.5px;color:#24354c;margin:4px 0;"><span style="display:inline-block;padding:1px 6px;margin-right:6px;border-radius:3px;background:${tb};color:${tc};font-size:11px;font-weight:700;">${esc(item.tag)}</span>${esc(item.text)}</div>`;
    }
    html += `</div>`;
  }

  // Brand Summary Table
  if (model.sections.brandSummary && model.brandRows.length) {
    html += secTitle('品牌汇总总览', `单位：辆`);
    html += `<table style="width:100%;border-collapse:collapse;"><thead><tr>
      <th style="${thStyle}">品牌</th>
      <th style="${thNum}">车型数</th>
      <th style="${thNum}">计划合计</th>
      <th style="${thNum}">占比</th>
      ${model.hasBaseline ? `<th style="${thNum}">基准合计</th><th style="${thNum}">净调整</th><th style="${thNum}">增减幅</th>` : ''}
    </tr></thead><tbody>`;
    const denom = model.grandTotal && model.grandTotal > 0 ? model.grandTotal : 0;
    for (const b of model.brandRows) {
      const share = denom && b.total != null ? `${((b.total * 100) / denom).toFixed(1)}%` : '—';
      html += `<tr>
        <td style="${tdBase}font-weight:600;">${esc(b.brand)}</td>
        <td style="${tdNum}">${b.models.filter(m => m.isRoot !== false).length}</td>
        <td style="${tdNum}font-weight:600;">${b.total == null ? '—' : fmt(b.total)}</td>
        <td style="${tdNum}">${share}</td>
        ${model.hasBaseline ? `<td style="${tdNum}">${b.baseTotal == null ? '—' : fmt(b.baseTotal)}</td><td style="${tdNum}color:${deltaColor(b.delta)};font-weight:600;">${minutesSigned(b.delta)}</td><td style="${tdNum}color:${deltaColor(b.delta)};">${minutesPct(b.delta, b.baseTotal) || '—'}</td>` : ''}
      </tr>`;
    }
    html += `<tr style="background:${p.totalBg};font-weight:700;">
      <td style="${tdBase}font-weight:700;">合计</td>
      <td style="${tdNum}font-weight:700;">${model.modelRows.length}</td>
      <td style="${tdNum}font-weight:700;">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td>
      <td style="${tdNum}font-weight:700;">${denom ? '100.0%' : '—'}</td>
      ${model.hasBaseline ? `<td style="${tdNum}font-weight:700;">${model.grandBase == null ? '—' : fmt(model.grandBase)}</td><td style="${tdNum}color:${deltaColor(model.grandDelta)};font-weight:700;">${minutesSigned(model.grandDelta)}</td><td style="${tdNum}color:${deltaColor(model.grandDelta)};font-weight:700;">${minutesPct(model.grandDelta, model.grandBase) || '—'}</td>` : ''}
    </tr></tbody></table>`;
  }

  // Top Changes
  if (model.sections.topChanges && model.hasBaseline) {
    html += secTitle('重点调量车型', `对比基准：${model.baselineLabel}`);
    if (!model.topChanges.length) {
      html += `<p style="margin:6px 0;font-size:12.5px;color:#64748b;">所选周期内各车型计划量较基准无变动。</p>`;
    } else {
      html += `<table style="width:100%;border-collapse:collapse;"><thead><tr>
        <th style="${thStyle}">车型</th>
        <th style="${thNum}">基准合计</th>
        <th style="${thNum}">本期合计</th>
        <th style="${thNum}">净调整</th>
        <th style="${thStyle}">主要变动月份</th>
      </tr></thead><tbody>`;
      for (const m of model.topChanges.slice(0, 12)) {
        const peaks = m.peaks.map(pk => `${minutesMonthLabel(pk.month)} ${minutesSigned(pk.delta)}`).join('、') || '—';
        html += `<tr>
          <td style="${tdBase}font-weight:600;">${esc(m.label)}</td>
          <td style="${tdNum}">${m.baseTotal == null ? '—' : fmt(m.baseTotal)}</td>
          <td style="${tdNum}font-weight:600;">${m.total == null ? '—' : fmt(m.total)}</td>
          <td style="${tdNum}color:${deltaColor(m.delta)};font-weight:600;">${minutesSigned(m.delta)}</td>
          <td style="${tdBase}color:#42546d;">${esc(peaks)}</td>
        </tr>`;
      }
      html += `</tbody></table>`;
    }
  }

  // Monthly Table
  if (model.sections.monthlyTable && model.periodMonths.length) {
    html += secTitle('分月SOP计划明细', '单位：辆');
    html += `<table style="width:100%;border-collapse:collapse;"><thead><tr>
      <th style="${thStyle}">品牌 / 车型${model.includeVersions ? ' / 版本' : ''}</th>
      ${model.periodMonths.map(m => `<th style="${thNum}">${esc(minutesMonthLabel(m))}</th>`).join('')}
      <th style="${thNum}">合计</th>
      ${model.hasBaseline ? `<th style="${thNum}">较基准</th>` : ''}
    </tr></thead><tbody>`;
    for (const b of model.brandRows) {
      html += `<tr style="background:${p.brandBg};font-weight:700;">
        <td style="${tdBase}font-weight:700;">${esc(b.brand)}</td>
        ${model.periodMonths.map(m => `<td style="${tdNum}font-weight:700;">${b.monthly[m] == null ? '—' : fmt(b.monthly[m])}</td>`).join('')}
        <td style="${tdNum}font-weight:700;">${b.total == null ? '—' : fmt(b.total)}</td>
        ${model.hasBaseline ? `<td style="${tdNum}color:${deltaColor(b.delta)};font-weight:700;">${minutesSigned(b.delta)}</td>` : ''}
      </tr>`;
      for (const m of b.models) {
        html += `<tr>
          <td style="${tdBase}padding-left:18px;">${esc(m.model)}</td>
          ${model.periodMonths.map(mo => `<td style="${tdNum}">${m.monthly[mo] == null ? '—' : fmt(m.monthly[mo])}</td>`).join('')}
          <td style="${tdNum}font-weight:600;">${m.total == null ? '—' : fmt(m.total)}</td>
          ${model.hasBaseline ? `<td style="${tdNum}color:${deltaColor(m.delta)};">${minutesSigned(m.delta)}</td>` : ''}
        </tr>`;
        if (model.includeVersions) {
          for (const v of m.versions || []) {
            html += `<tr style="background:#fafcff;">
              <td style="${tdBase}padding-left:32px;color:#4f6078;font-size:11.5px;">${esc(v.version)}</td>
              ${model.periodMonths.map(mo => `<td style="${tdNum}font-size:11.5px;color:#4f6078;">${v.monthly[mo] == null ? '—' : fmt(v.monthly[mo])}</td>`).join('')}
              <td style="${tdNum}font-size:11.5px;color:#4f6078;">${v.total == null ? '—' : fmt(v.total)}</td>
              ${model.hasBaseline ? `<td style="${tdNum}font-size:11.5px;color:${deltaColor(v.delta)};">${minutesSigned(v.delta)}</td>` : ''}
            </tr>`;
          }
        }
      }
    }
    html += `<tr style="background:${p.totalBg};font-weight:700;">
      <td style="${tdBase}font-weight:700;">合计</td>
      ${model.grandMonths.map(v => `<td style="${tdNum}font-weight:700;">${v == null ? '—' : fmt(v)}</td>`).join('')}
      <td style="${tdNum}font-weight:700;">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td>
      ${model.hasBaseline ? `<td style="${tdNum}color:${deltaColor(model.grandDelta)};font-weight:700;">${minutesSigned(model.grandDelta)}</td>` : ''}
    </tr></tbody></table>`;
  }

  // Resolutions
  if (model.sections.resolutions && model.resolutions.length) {
    html += secTitle('会议决议事项');
    model.resolutions.forEach((line, i) => {
      html += `<div style="margin:6px 0;padding:8px 12px;border:1px solid ${p.border};background:#fbfcfe;font-size:12.5px;border-radius:${p.isRed ? '2px' : '6px'};">
        <strong style="color:${p.accent};margin-right:8px;">${i + 1}.</strong>${esc(line)}
      </div>`;
    });
  }

  // Action Items
  if (model.sections.actions && model.actions.length) {
    html += secTitle('后续待办跟踪');
    html += `<table style="width:100%;border-collapse:collapse;"><thead><tr>
      <th style="${thStyle}">待办事项</th>
      <th style="${thStyle}width:130px;">责任人</th>
      <th style="${thStyle}width:120px;">截止日期</th>
    </tr></thead><tbody>`;
    for (const a of model.actions) {
      html += `<tr>
        <td style="${tdBase}">${esc(a.task)}</td>
        <td style="${tdBase}">${esc(a.owner)}</td>
        <td style="${tdBase}">${esc(a.due)}</td>
      </tr>`;
    }
    html += `</tbody></table>`;
  }

  // Footer
  html += `<div style="margin-top:22px;padding-top:10px;border-top:1px solid ${p.border};font-size:11.5px;color:#6b7a90;">
    销量截至：${esc(model.salesThrough)}${model.planEndLabel ? ` · 计划至：${esc(model.planEndLabel)}` : ''} · 生成时间：${esc(model.generatedAt)}${model.author ? ` · 整理人：${esc(model.author)}` : ''}
  </div>`;
  html += `</div></div>`;
  return html;
}

function renderMinutesDocument(model, { inlineStyles = false, standalone = false } = {}) {
  if (inlineStyles) return renderMinutesBodyInline(model);

  const deltaPill = (delta, base) => {
    if (delta == null) return '';
    const tone = minutesTone(delta);
    const pctText = minutesPct(delta, base);
    return `<span class="minutes-delta-pill ${tone}">${minutesSigned(delta)}${pctText ? ` (${pctText})` : ''}</span>`;
  };
  const deltaClass = delta => `delta-${minutesTone(delta)}`;

  let secNo = 0;
  const secTitle = (title, note = '') => {
    secNo++;
    return `<h3 class="minutes-sec-title"><span class="minutes-sec-num">${String(secNo).padStart(2, '0')}</span><span>${esc(title)}</span>${note ? `<span class="minutes-sec-note">${esc(note)}</span>` : ''}</h3>`;
  };

  const avgMonth = model.grandTotal != null && model.periodMonths.length
    ? Math.round(model.grandTotal / model.periodMonths.length)
    : null;

  const kpisHtml = !model.sections.kpis ? '' : `<div class="minutes-kpis">
    <div class="minutes-kpi">
      <span class="minutes-kpi-label">SOP计划总量</span>
      <div class="minutes-kpi-value">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}${model.grandTotal == null ? '' : '<small>辆</small>'}</div>
      <div class="minutes-kpi-foot">${model.hasBaseline && model.grandDelta != null ? deltaPill(model.grandDelta, model.grandBase) : `<span>${model.periodMonths.length}个月累计</span>`}</div>
    </div>
    <div class="minutes-kpi">
      <span class="minutes-kpi-label">覆盖车型 / 品牌</span>
      <div class="minutes-kpi-value">${model.modelRows.length}<small>款 / ${model.brandRows.length} 品牌</small></div>
      <div class="minutes-kpi-foot"><span>${model.missingModels > 0 ? `${model.missingModels} 款待补填` : '计划覆盖完整'}</span></div>
    </div>
    ${model.hasBaseline
      ? `<div class="minutes-kpi">
          <span class="minutes-kpi-label">较${esc(model.baselineLabel)}</span>
          <div class="minutes-kpi-value">${model.grandDelta == null ? '—' : minutesSigned(model.grandDelta)}${model.grandDelta == null ? '' : '<small>辆</small>'}</div>
          <div class="minutes-kpi-foot"><span class="minutes-delta-pill up">↑${model.upCount}</span><span class="minutes-delta-pill down">↓${model.downCount}</span><span>平${model.flatCount}</span></div>
        </div>`
      : `<div class="minutes-kpi">
          <span class="minutes-kpi-label">月均计划量</span>
          <div class="minutes-kpi-value">${avgMonth == null ? '—' : fmt(avgMonth)}${avgMonth == null ? '' : '<small>辆/月</small>'}</div>
          <div class="minutes-kpi-foot"><span>${esc(minutesMonthLabel(model.periodMonths[0] || ''))} 起</span></div>
        </div>`}
    ${model.lockRef
      ? `<div class="minutes-kpi">
          <span class="minutes-kpi-label">最新月交车锁单</span>
          <div class="minutes-kpi-value">${fmt(model.lockRef.value)}<small>辆</small></div>
          <div class="minutes-kpi-foot"><span class="minutes-delta-pill flat">${esc(minutesMonthLabel(model.lockRef.month))}</span><span>锁单参考</span></div>
        </div>`
      : `<div class="minutes-kpi">
          <span class="minutes-kpi-label">重点调量车型</span>
          <div class="minutes-kpi-value">${model.topChanges.length}<small>款</small></div>
          <div class="minutes-kpi-foot"><span>${model.recordId ? `档案 ${esc(model.recordId)}` : '本次决议范围'}</span></div>
        </div>`}
  </div>`;

  const highlightsHtml = !model.sections.highlights || !model.highlights.length ? '' : `<div class="minutes-highlights">
    <div class="minutes-highlights-title">核心结论速览</div>
    <ul>${model.highlights.map(item => `<li><span class="minutes-tag${item.warn ? ' warn' : ''}">${esc(item.tag)}</span><span>${esc(item.text)}</span></li>`).join('')}</ul>
  </div>`;

  const denom = model.grandTotal && model.grandTotal > 0 ? model.grandTotal : 0;
  const brandHtml = !model.sections.brandSummary || !model.brandRows.length ? '' : `<section class="minutes-section">
    ${secTitle('品牌汇总总览', '单位：辆')}
    <div class="minutes-table-wrap"><table class="minutes-table"><thead><tr>
      <th>品牌</th><th class="num">车型数</th><th class="num">计划合计</th><th class="num">占比</th>
      ${model.hasBaseline ? `<th class="num">基准合计</th><th class="num">净调整</th><th class="num">增减幅</th>` : ''}
    </tr></thead><tbody>
      ${model.brandRows.map(b => {
        const sharePct = denom && b.total != null ? (b.total * 100) / denom : null;
        return `<tr>
          <td><strong>${esc(b.brand)}</strong></td>
          <td class="num">${b.models.filter(m => m.isRoot !== false).length}</td>
          <td class="num"><strong>${b.total == null ? '<span class="muted">—</span>' : fmt(b.total)}</strong></td>
          <td class="num">${sharePct == null ? '<span class="muted">—</span>' : `<span class="minutes-share-cell"><span class="minutes-share-bar"><span class="minutes-share-fill" style="width:${Math.min(100, sharePct).toFixed(1)}%"></span></span><span>${sharePct.toFixed(1)}%</span></span>`}</td>
          ${model.hasBaseline ? `<td class="num">${b.baseTotal == null ? '<span class="muted">—</span>' : fmt(b.baseTotal)}</td><td class="num ${deltaClass(b.delta)}">${minutesSigned(b.delta)}</td><td class="num ${deltaClass(b.delta)}">${minutesPct(b.delta, b.baseTotal) || '—'}</td>` : ''}
        </tr>`;
      }).join('')}
      <tr class="is-total">
        <td>合计</td><td class="num">${model.modelRows.length}</td>
        <td class="num">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td>
        <td class="num">${denom ? '100.0%' : '—'}</td>
        ${model.hasBaseline ? `<td class="num">${model.grandBase == null ? '—' : fmt(model.grandBase)}</td><td class="num ${deltaClass(model.grandDelta)}">${minutesSigned(model.grandDelta)}</td><td class="num ${deltaClass(model.grandDelta)}">${minutesPct(model.grandDelta, model.grandBase) || '—'}</td>` : ''}
      </tr>
    </tbody></table></div>
  </section>`;

  const changesHtml = !model.sections.topChanges || !model.hasBaseline ? '' : `<section class="minutes-section">
    ${secTitle('重点调量车型', `对比基准：${model.baselineLabel}`)}
    ${model.topChanges.length
      ? `<div class="minutes-table-wrap"><table class="minutes-table"><thead><tr>
          <th>车型</th><th class="num">基准合计</th><th class="num">本期合计</th><th class="num">净调整</th><th>主要变动月份</th>
        </tr></thead><tbody>
          ${model.topChanges.slice(0, 12).map(m => `<tr>
            <td><strong>${esc(m.label)}</strong></td>
            <td class="num">${m.baseTotal == null ? '<span class="muted">—</span>' : fmt(m.baseTotal)}</td>
            <td class="num"><strong>${m.total == null ? '<span class="muted">—</span>' : fmt(m.total)}</strong></td>
            <td class="num ${deltaClass(m.delta)}">${minutesSigned(m.delta)}</td>
            <td class="minutes-peak-list">${esc(m.peaks.map(pk => `${minutesMonthLabel(pk.month)} ${minutesSigned(pk.delta)}`).join('、') || '—')}</td>
          </tr>`).join('')}
        </tbody></table></div>`
      : '<p style="margin:6px 0;color:#64748b;font-size:12.5px;">所选周期内各车型计划量较基准无变动。</p>'}
  </section>`;

  const monthlyHtml = !model.sections.monthlyTable || !model.periodMonths.length ? '' : `<section class="minutes-section">
    ${secTitle('分月SOP计划明细', '单位：辆')}
    <div class="minutes-table-wrap"><table class="minutes-table"><thead><tr>
      <th>品牌 / 车型${model.includeVersions ? ' / 版本' : ''}</th>
      ${model.periodMonths.map(m => `<th class="num">${esc(minutesMonthLabel(m))}</th>`).join('')}
      <th class="num">合计</th>
      ${model.hasBaseline ? '<th class="num">较基准</th>' : ''}
    </tr></thead><tbody>
      ${model.brandRows.map(b => {
        const bRow = `<tr class="is-brand"><td>${esc(b.brand)}</td>${model.periodMonths.map(m => `<td class="num">${b.monthly[m] == null ? '<span class="muted">—</span>' : fmt(b.monthly[m])}</td>`).join('')}<td class="num">${b.total == null ? '—' : fmt(b.total)}</td>${model.hasBaseline ? `<td class="num ${deltaClass(b.delta)}">${minutesSigned(b.delta)}</td>` : ''}</tr>`;
        const mRows = b.models.map(m => {
          const main = `<tr><td style="padding-left:20px;">${esc(m.model)}</td>${model.periodMonths.map(mo => `<td class="num">${m.monthly[mo] == null ? '<span class="muted">—</span>' : fmt(m.monthly[mo])}</td>`).join('')}<td class="num"><strong>${m.total == null ? '—' : fmt(m.total)}</strong></td>${model.hasBaseline ? `<td class="num ${deltaClass(m.delta)}">${minutesSigned(m.delta)}</td>` : ''}</tr>`;
          const vRows = !model.includeVersions ? '' : (m.versions || []).map(v =>
            `<tr class="is-version"><td>${esc(v.version)}</td>${model.periodMonths.map(mo => `<td class="num">${v.monthly[mo] == null ? '<span class="muted">—</span>' : fmt(v.monthly[mo])}</td>`).join('')}<td class="num">${v.total == null ? '—' : fmt(v.total)}</td>${model.hasBaseline ? `<td class="num ${deltaClass(v.delta)}">${minutesSigned(v.delta)}</td>` : ''}</tr>`
          ).join('');
          return main + vRows;
        }).join('');
        return bRow + mRows;
      }).join('')}
      <tr class="is-total"><td>合计</td>${model.grandMonths.map(v => `<td class="num">${v == null ? '—' : fmt(v)}</td>`).join('')}<td class="num">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td>${model.hasBaseline ? `<td class="num ${deltaClass(model.grandDelta)}">${minutesSigned(model.grandDelta)}</td>` : ''}</tr>
    </tbody></table></div>
  </section>`;

  const resolutionsHtml = !model.sections.resolutions || !model.resolutions.length ? '' : `<section class="minutes-section">
    ${secTitle('会议决议事项')}
    <ol class="minutes-resolutions">${model.resolutions.map((line, i) => `<li><span class="minutes-res-index">${i + 1}</span><span>${esc(line)}</span></li>`).join('')}</ol>
  </section>`;

  const actionsHtml = !model.sections.actions || !model.actions.length ? '' : `<section class="minutes-section">
    ${secTitle('后续待办跟踪')}
    <div class="minutes-table-wrap"><table class="minutes-table"><thead><tr>
      <th>待办事项</th><th style="width:130px;">责任人</th><th style="width:120px;">截止日期</th>
    </tr></thead><tbody>
      ${model.actions.map(a => `<tr><td>${esc(a.task)}</td><td>${esc(a.owner)}</td><td>${esc(a.due)}</td></tr>`).join('')}
    </tbody></table></div>
  </section>`;

  const paper = `<article class="minutes-paper theme-${model.theme}">
    <header class="minutes-header">
      <div class="minutes-header-top">
        <span class="minutes-level-pill">${esc(model.levelLabel)}${model.isDraftPreview ? ' · 维护预览稿' : ''}</span>
        <span class="minutes-doc-code">${esc(model.period)} · 第 ${esc(model.meetingNo)} 次${model.recordId ? ` · ${esc(model.recordId)}` : ''}</span>
      </div>
      <h1 class="minutes-doc-title">${esc(model.title)}</h1>
      <p class="minutes-doc-subtitle">${esc(model.scopeLabel)} · 计划覆盖 ${esc(minutesMonthRangeText(model.periodMonths))}</p>
      <div class="minutes-meta-grid">
        <div class="minutes-meta-item"><span>决议日期</span><strong>${esc(model.meetingDate || '待补填')}</strong></div>
        <div class="minutes-meta-item"><span>会议期次</span><strong>${esc(model.period)} 第 ${esc(model.meetingNo)} 次</strong></div>
        <div class="minutes-meta-item"><span>主持人 / 召集</span><strong>${esc(model.host || '—')}</strong></div>
        <div class="minutes-meta-item"><span>纪要整理</span><strong>${esc(model.author || '—')}</strong></div>
      </div>
    </header>
    ${kpisHtml}
    ${highlightsHtml}
    ${brandHtml}
    ${changesHtml}
    ${monthlyHtml}
    ${resolutionsHtml}
    ${actionsHtml}
    <footer class="minutes-doc-footer">
      <span>销量截至：${esc(model.salesThrough)}${model.planEndLabel ? ` · 计划至：${esc(model.planEndLabel)}` : ''}</span>
      <span>生成时间：${esc(model.generatedAt)}${model.author ? ` · 整理人：${esc(model.author)}` : ''}</span>
    </footer>
  </article>`;

  if (!standalone) return paper;

  // Standalone offline HTML export embeds exact styling directly.
  const embeddedCss = `
    *{box-sizing:border-box}
    body{margin:0;padding:28px 18px;background:#e9eef5;font-family:"Microsoft YaHei UI","Microsoft YaHei","PingFang SC",sans-serif;color:#1c2a3f}
    .minutes-paper{max-width:860px;margin:0 auto;background:#fff;border:1px solid #d5deeb;border-radius:10px;box-shadow:0 10px 30px rgba(15,39,82,.08);padding:34px 38px 30px;font-size:13px;line-height:1.55;overflow:hidden;position:relative}
    .minutes-paper.theme-executive::before{content:"";position:absolute;inset:0 0 auto 0;height:5px;background:linear-gradient(90deg,#13346b 0%,#2859f5 65%,#3b82f6 100%)}
    .minutes-header{display:flex;flex-direction:column;gap:8px;padding-bottom:16px;border-bottom:1px solid #e1e8f2}
    .minutes-header-top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
    .minutes-level-pill{display:inline-flex;padding:3px 10px;border-radius:999px;background:#edf2ff;color:#1e46b8;font-size:11.5px;font-weight:700}
    .minutes-doc-code{font-size:11.5px;color:#6b7a90}
    .minutes-doc-title{margin:2px 0 0;font-size:22px;font-weight:700;color:#0f2447;line-height:1.3}
    .minutes-doc-subtitle{margin:0;font-size:13px;color:#53647c}
    .minutes-meta-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px 14px;margin-top:10px;padding:11px 14px;border-radius:8px;background:#f4f7fc;border:1px solid #e3eaf4}
    .minutes-meta-item{display:flex;flex-direction:column;gap:1px}.minutes-meta-item span{font-size:11px;color:#6b7a90}.minutes-meta-item strong{font-size:12.5px;color:#162a47}
    .minutes-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:18px}
    .minutes-kpi{background:#fbfdff;border:1px solid #dce5f2;border-radius:10px;padding:13px 14px;display:flex;flex-direction:column;gap:4px}
    .minutes-kpi-label{font-size:11.5px;color:#5d6f87;font-weight:600}.minutes-kpi-value{font-size:21px;font-weight:700;color:#0f2447;line-height:1.2;font-variant-numeric:tabular-nums}.minutes-kpi-value small{font-size:12px;font-weight:500;color:#64748b;margin-left:2px}
    .minutes-kpi-foot{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:11.5px;color:#64748b}
    .minutes-delta-pill{display:inline-flex;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:650}.minutes-delta-pill.up{background:#e8f7ef;color:#14764a}.minutes-delta-pill.down{background:#fdeeed;color:#b42323}.minutes-delta-pill.flat{background:#eef2f6;color:#4b5c74}
    .minutes-highlights{margin-top:16px;padding:13px 16px;border-radius:8px;background:#f8faff;border:1px solid #dce6f8;border-left:3.5px solid #2859f5}
    .minutes-highlights-title{margin:0 0 8px;font-size:12.5px;font-weight:700;color:#163a75}.minutes-highlights ul{margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:6px}
    .minutes-highlights li{display:flex;align-items:baseline;gap:8px;font-size:12.5px;color:#24354c}.minutes-tag{flex:0 0 auto;padding:1px 6px;border-radius:4px;background:#e6eeff;color:#1e46b8;font-size:11px;font-weight:700}.minutes-tag.warn{background:#fff3d6;color:#8a5607}
    .minutes-section{margin-top:22px}.minutes-sec-title{display:flex;align-items:center;gap:8px;margin:0 0 10px;padding-bottom:6px;border-bottom:1px solid #e1e8f2;font-size:14px;font-weight:700;color:#0f2447}
    .minutes-sec-num{display:inline-flex;align-items:center;justify-content:center;width:22px;height:20px;border-radius:5px;background:#13346b;color:#fff;font-size:11px;font-weight:700}.minutes-sec-note{margin-left:auto;font-size:11.5px;font-weight:500;color:#6b7a90}
    .minutes-table-wrap{width:100%;overflow-x:auto;border:1px solid #dce5f2;border-radius:8px}.minutes-table{width:100%;border-collapse:collapse;font-size:12px;font-variant-numeric:tabular-nums}
    .minutes-table th,.minutes-table td{padding:7px 9px;border-bottom:1px solid #e6ecf4;border-right:1px solid #eef2f7;text-align:left;vertical-align:middle}.minutes-table tr>:last-child{border-right:0}.minutes-table tbody tr:last-child>*{border-bottom:0}
    .minutes-table thead th{background:#eef4fc;color:#1e3a63;font-weight:700;white-space:nowrap;border-bottom:1px solid #cfdced}.minutes-table th.num,.minutes-table td.num{text-align:right;white-space:nowrap}
    .minutes-table tr.is-brand>*{background:#edf4fd;font-weight:700;color:#163058}.minutes-table tr.is-total>*{background:#e1ecfa;font-weight:700;color:#102a56;border-top:1.5px solid #9ab3d4}
    .minutes-table tr.is-version>td:first-child{padding-left:24px;color:#4f6078}.minutes-table tr.is-version>*{background:#fafcff;font-size:11.5px}
    .muted{color:#8b98aa}.delta-up{color:#14764a;font-weight:650}.delta-down{color:#b42323;font-weight:650}.delta-flat{color:#7a8799}
    .minutes-share-cell{display:inline-flex;align-items:center;justify-content:flex-end;gap:6px}.minutes-share-bar{display:inline-block;width:56px;height:6px;border-radius:999px;background:#e4ecf7;overflow:hidden}.minutes-share-fill{display:block;height:100%;border-radius:999px;background:#2859f5}
    .minutes-resolutions{margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:7px}.minutes-resolutions li{display:flex;gap:10px;padding:9px 12px;border:1px solid #e2e9f2;border-radius:8px;background:#fbfcfe;font-size:12.5px}
    .minutes-res-index{flex:0 0 auto;width:20px;height:20px;border-radius:999px;background:#edf2ff;color:#1e46b8;font-size:11.5px;font-weight:700;display:inline-flex;align-items:center;justify-content:center}
    .minutes-doc-footer{margin-top:24px;padding-top:12px;border-top:1px solid #e1e8f2;display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:11.5px;color:#6b7a90}
    .minutes-paper.theme-redhead{border-radius:2px;border-color:#d6dbe3}.minutes-paper.theme-redhead .minutes-header{text-align:center;align-items:center;border-bottom:2.5px solid #b42323;position:relative}.minutes-paper.theme-redhead .minutes-header::after{content:"";position:absolute;left:0;right:0;bottom:-6px;height:1px;background:#b42323}
    .minutes-paper.theme-redhead .minutes-header-top{justify-content:center}.minutes-paper.theme-redhead .minutes-level-pill{background:transparent;color:#b42323;border:1px solid #b42323;border-radius:2px}.minutes-paper.theme-redhead .minutes-doc-title{color:#b42323}
    .minutes-paper.theme-redhead .minutes-meta-grid{width:100%;text-align:left;background:#f6f7f9;border-radius:2px}.minutes-paper.theme-redhead .minutes-kpi{background:#f6f7f9;border-top:2.5px solid #b42323;border-radius:2px}.minutes-paper.theme-redhead .minutes-kpi-value{color:#b42323}
    .minutes-paper.theme-redhead .minutes-highlights{background:#f5f7fa;border-left:3.5px solid #17458f;border-radius:2px}.minutes-paper.theme-redhead .minutes-highlights-title{color:#17458f}.minutes-paper.theme-redhead .minutes-tag{background:#e6ecf5;color:#17458f;border-radius:2px}
    .minutes-paper.theme-redhead .minutes-sec-title{color:#b42323}.minutes-paper.theme-redhead .minutes-sec-num{background:#b42323;border-radius:2px}.minutes-paper.theme-redhead .minutes-table thead th{background:#f2f4f7;color:#243041}
    .minutes-paper.theme-redhead .minutes-table tr.is-brand>*{background:#f3f5f8;color:#1c2a3f}.minutes-paper.theme-redhead .minutes-table tr.is-total>*{background:#e8ecf2;color:#111d2e}.minutes-paper.theme-redhead .minutes-share-fill{background:#17458f}
    .minutes-paper.theme-redhead .minutes-res-index{background:#b42323;color:#fff;border-radius:2px}
    @media print{@page{size:A4 portrait;margin:12mm}body{padding:0;background:#fff}.minutes-paper{max-width:none;border:0;box-shadow:none;padding:0;-webkit-print-color-adjust:exact;print-color-adjust:exact}.minutes-kpi,.minutes-highlights,.minutes-table tr,.minutes-resolutions li{break-inside:avoid}}
  `;
  return `<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(model.title)}</title><style>${embeddedCss}</style></head><body>${paper}</body></html>`;
}

function renderMinutesMarkdown(model) {
  const lines = [];
  lines.push(`# ${model.title}`);
  lines.push('');
  lines.push(`> **级别**：${model.levelLabel} | **期次**：${model.period} 第 ${model.meetingNo} 次 | **决议日期**：${model.meetingDate || '待补填'} | **范围**：${model.scopeLabel}`);
  if (model.host) lines.push(`> **主持人**：${model.host} | **纪要整理**：${model.author || '—'}`);
  lines.push('');

  if (model.sections.highlights && model.highlights.length) {
    lines.push('## 核心结论速览');
    for (const h of model.highlights) lines.push(`- **${h.tag}**：${h.text}`);
    lines.push('');
  }

  if (model.sections.brandSummary && model.brandRows.length) {
    lines.push('## 品牌汇总总览（单位：辆）');
    const head = ['品牌', '车型数', '计划合计', '占比'];
    if (model.hasBaseline) head.push('基准合计', '净调整', '增减幅');
    lines.push(`| ${head.join(' | ')} |`);
    lines.push(`| ${head.map(() => '---').join(' | ')} |`);
    const denom = model.grandTotal && model.grandTotal > 0 ? model.grandTotal : 0;
    for (const b of model.brandRows) {
      const row = [
        b.brand,
        String(b.models.filter(m => m.isRoot !== false).length),
        b.total == null ? '—' : fmt(b.total),
        denom && b.total != null ? `${((b.total * 100) / denom).toFixed(1)}%` : '—',
      ];
      if (model.hasBaseline) row.push(b.baseTotal == null ? '—' : fmt(b.baseTotal), minutesSigned(b.delta), minutesPct(b.delta, b.baseTotal) || '—');
      lines.push(`| ${row.join(' | ')} |`);
    }
    const totalRow = ['**合计**', String(model.modelRows.length), model.grandTotal == null ? '—' : `**${fmt(model.grandTotal)}**`, denom ? '100.0%' : '—'];
    if (model.hasBaseline) totalRow.push(model.grandBase == null ? '—' : fmt(model.grandBase), minutesSigned(model.grandDelta), minutesPct(model.grandDelta, model.grandBase) || '—');
    lines.push(`| ${totalRow.join(' | ')} |`);
    lines.push('');
  }

  if (model.sections.topChanges && model.hasBaseline && model.topChanges.length) {
    lines.push(`## 重点调量车型（对比：${model.baselineLabel}）`);
    lines.push('| 车型 | 基准合计 | 本期合计 | 净调整 | 主要变动月份 |');
    lines.push('| --- | --- | --- | --- | --- |');
    for (const m of model.topChanges.slice(0, 12)) {
      const peaks = m.peaks.map(pk => `${minutesMonthLabel(pk.month)} ${minutesSigned(pk.delta)}`).join('、') || '—';
      lines.push(`| ${m.label} | ${m.baseTotal == null ? '—' : fmt(m.baseTotal)} | ${m.total == null ? '—' : fmt(m.total)} | ${minutesSigned(m.delta)} | ${peaks} |`);
    }
    lines.push('');
  }

  if (model.sections.monthlyTable && model.periodMonths.length) {
    lines.push('## 分月SOP计划明细（单位：辆）');
    const head = ['品牌 / 车型', ...model.periodMonths.map(minutesMonthLabel), '合计'];
    if (model.hasBaseline) head.push('较基准');
    lines.push(`| ${head.join(' | ')} |`);
    lines.push(`| ${head.map(() => '---').join(' | ')} |`);
    for (const b of model.brandRows) {
      const bCells = [`**${b.brand}**`, ...model.periodMonths.map(m => b.monthly[m] == null ? '—' : fmt(b.monthly[m])), b.total == null ? '—' : `**${fmt(b.total)}**`];
      if (model.hasBaseline) bCells.push(minutesSigned(b.delta));
      lines.push(`| ${bCells.join(' | ')} |`);
      for (const m of b.models) {
        const mCells = [`　${m.model}`, ...model.periodMonths.map(mo => m.monthly[mo] == null ? '—' : fmt(m.monthly[mo])), m.total == null ? '—' : fmt(m.total)];
        if (model.hasBaseline) mCells.push(minutesSigned(m.delta));
        lines.push(`| ${mCells.join(' | ')} |`);
        if (model.includeVersions) {
          for (const v of m.versions || []) {
            const vCells = [`　　${v.version}`, ...model.periodMonths.map(mo => v.monthly[mo] == null ? '—' : fmt(v.monthly[mo])), v.total == null ? '—' : fmt(v.total)];
            if (model.hasBaseline) vCells.push(minutesSigned(v.delta));
            lines.push(`| ${vCells.join(' | ')} |`);
          }
        }
      }
    }
    const gCells = ['**合计**', ...model.grandMonths.map(v => v == null ? '—' : `**${fmt(v)}**`), model.grandTotal == null ? '—' : `**${fmt(model.grandTotal)}**`];
    if (model.hasBaseline) gCells.push(minutesSigned(model.grandDelta));
    lines.push(`| ${gCells.join(' | ')} |`);
    lines.push('');
  }

  if (model.sections.resolutions && model.resolutions.length) {
    lines.push('## 会议决议事项');
    model.resolutions.forEach((line, i) => lines.push(`${i + 1}. ${line}`));
    lines.push('');
  }

  if (model.sections.actions && model.actions.length) {
    lines.push('## 后续待办跟踪');
    lines.push('| 待办事项 | 责任人 | 截止日期 |');
    lines.push('| --- | --- | --- |');
    for (const a of model.actions) lines.push(`| ${a.task} | ${a.owner} | ${a.due} |`);
    lines.push('');
  }

  lines.push(`---`);
  lines.push(`销量截至：${model.salesThrough}${model.planEndLabel ? ` · 计划至：${model.planEndLabel}` : ''} · 生成时间：${model.generatedAt}`);
  return lines.join('\n');
}

async function copyPlainText(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch { /* Fall through to execCommand for intranet HTTP origins. */ }
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
  document.body.appendChild(ta);
  ta.select();
  try {
    return document.execCommand('copy');
  } finally {
    ta.remove();
  }
}

function minutesKpiCards(model) {
  const months = model.periodMonths;
  const avgMonth = model.grandTotal != null && months.length ? Math.round(model.grandTotal / months.length) : null;
  const cards = [
    {
      label: 'SOP计划总量',
      value: model.grandTotal == null ? '—' : fmt(model.grandTotal),
      unit: model.grandTotal == null ? '' : '辆',
      tone: model.hasBaseline && model.grandDelta != null ? minutesTone(model.grandDelta) : 'flat',
      pill: model.hasBaseline && model.grandDelta != null ? `${minutesSigned(model.grandDelta)}${minutesPct(model.grandDelta, model.grandBase) ? ` (${minutesPct(model.grandDelta, model.grandBase)})` : ''}` : '',
      sub: model.hasBaseline && model.grandDelta != null ? '' : `${months.length}个月累计`,
    },
    {
      label: '覆盖车型 / 品牌',
      value: `${model.modelRows.length}`,
      unit: `款 / ${model.brandRows.length} 品牌`,
      tone: 'flat',
      pill: '',
      sub: model.missingModels > 0 ? `${model.missingModels} 款待补填` : '计划覆盖完整',
    },
  ];
  if (model.hasBaseline) {
    cards.push({
      label: `较${model.baselineLabel}`,
      value: model.grandDelta == null ? '—' : minutesSigned(model.grandDelta),
      unit: model.grandDelta == null ? '' : '辆',
      tone: minutesTone(model.grandDelta),
      pill: `↑${model.upCount} ↓${model.downCount}`,
      sub: `持平 ${model.flatCount} 款`,
    });
  } else {
    cards.push({
      label: '月均计划量',
      value: avgMonth == null ? '—' : fmt(avgMonth),
      unit: avgMonth == null ? '' : '辆/月',
      tone: 'flat',
      pill: '',
      sub: `${minutesMonthLabel(months[0] || '')} 起`,
    });
  }
  if (model.lockRef) {
    cards.push({
      label: '最新月交车锁单',
      value: fmt(model.lockRef.value),
      unit: '辆',
      tone: 'flat',
      pill: minutesMonthLabel(model.lockRef.month),
      sub: '锁单参考',
    });
  } else {
    cards.push({
      label: '重点调量车型',
      value: `${model.topChanges.length}`,
      unit: '款',
      tone: 'flat',
      pill: '',
      sub: model.recordId ? `档案 ${model.recordId}` : '本次决议范围',
    });
  }
  return cards;
}

function renderMinutesDeck(model) {
  const themeCls = `theme-${model.theme}`;
  const months = model.periodMonths;
  const deltaClass = d => `delta-${minutesTone(d)}`;
  const slides = [];
  const kpis = minutesKpiCards(model);
  const denom = model.grandTotal && model.grandTotal > 0 ? model.grandTotal : 0;

  const slideHead = (title, subtitle = '', badge = '') => `
    <div class="slide-head">
      <div class="slide-head-left">
        <h3>${esc(title)}</h3>
        ${subtitle ? `<p>${esc(subtitle)}</p>` : ''}
      </div>
      ${badge ? `<span class="slide-badge">${esc(badge)}</span>` : ''}
    </div>`;

  // Slide 1: Cover
  const coverBody = model.theme === 'redhead'
    ? `<div class="slide-cover-red">
        <span class="slide-level-pill">${esc(model.levelLabel)}${model.isDraftPreview ? ' · 维护预览稿' : ''}</span>
        <h1>${esc(model.title)}</h1>
        <p class="slide-cover-sub">${esc(model.scopeLabel)} · 计划覆盖 ${esc(minutesMonthRangeText(months))}</p>
        <div class="slide-red-divider"></div>
        <div class="slide-meta-bar">
          <div><span>决议日期</span><strong>${esc(model.meetingDate || '待补填')}</strong></div>
          <div><span>会议期次</span><strong>${esc(model.period)} 第${esc(model.meetingNo)}次</strong></div>
          <div><span>主持人</span><strong>${esc(model.host || '—')}</strong></div>
          <div><span>纪要整理</span><strong>${esc(model.author || '—')}</strong></div>
        </div>
        <div class="slide-cover-foot">销量截至 ${esc(model.salesThrough)} · 生成时间 ${esc(model.generatedAt)}</div>
      </div>`
    : `<div class="slide-cover-exec">
        <div class="slide-cover-side">
          <span class="slide-kicker">SOP 计委会</span>
          <strong>会议纪要<br><small>汇报胶片</small></strong>
          <div class="slide-side-stat">
            <span>${model.grandTotal != null ? `总计划 ${fmt(model.grandTotal)} 辆` : '实时计划口径'}</span>
            <span>${model.brandRows.length} 个品牌 · ${model.modelRows.length} 款车型</span>
          </div>
        </div>
        <div class="slide-cover-main">
          <span class="slide-level-pill">${esc(model.levelLabel)}${model.isDraftPreview ? ' · 维护预览稿' : ''}</span>
          <h1>${esc(model.title)}</h1>
          <p class="slide-cover-sub">${esc(model.scopeLabel)} · 计划覆盖 ${esc(minutesMonthRangeText(months))}</p>
          <div class="slide-meta-bar">
            <div><span>决议日期</span><strong>${esc(model.meetingDate || '待补填')}</strong></div>
            <div><span>会议期次</span><strong>${esc(model.period)} 第${esc(model.meetingNo)}次</strong></div>
            <div><span>主持人</span><strong>${esc(model.host || '—')}</strong></div>
            <div><span>纪要整理</span><strong>${esc(model.author || '—')}</strong></div>
          </div>
          <div class="slide-cover-foot">销量截至 ${esc(model.salesThrough)} · 生成时间 ${esc(model.generatedAt)}</div>
        </div>
      </div>`;
  slides.push({ kind: 'cover', body: coverBody });

  // Slide 2: Overview KPIs + Highlights + Brand Summary
  if (model.sections.kpis || model.sections.highlights || model.sections.brandSummary) {
    const kpiHtml = !model.sections.kpis ? '' : `<div class="slide-kpis">${kpis.map(k => `
      <div class="slide-kpi">
        <span class="slide-kpi-label">${esc(k.label)}</span>
        <div class="slide-kpi-val">${esc(k.value)}${k.unit ? `<small>${esc(k.unit)}</small>` : ''}</div>
        <div class="slide-kpi-foot">${k.pill ? `<span class="minutes-delta-pill ${k.tone}">${esc(k.pill)}</span>` : ''}${k.sub ? `<span>${esc(k.sub)}</span>` : ''}</div>
      </div>`).join('')}</div>`;
    const showHl = model.sections.highlights && model.highlights.length > 0;
    const showBr = model.sections.brandSummary && model.brandRows.length > 0;
    const hlHtml = !showHl ? '' : `<div class="slide-callout">
      <div class="slide-callout-title">核心结论速览</div>
      <ul>${model.highlights.slice(0, 6).map(item => `<li><span class="minutes-tag${item.warn ? ' warn' : ''}">${esc(item.tag)}</span><span>${esc(item.text)}</span></li>`).join('')}</ul>
    </div>`;
    const brHtml = !showBr ? '' : `<div class="slide-table-box"><table class="minutes-table slide-table"><thead><tr>
      <th>品牌</th><th class="num">车型</th><th class="num">计划合计</th><th class="num">占比</th>
      ${model.hasBaseline ? '<th class="num">净调整</th><th class="num">增减幅</th>' : ''}
    </tr></thead><tbody>
      ${model.brandRows.slice(0, 10).map(b => {
        const sharePct = denom && b.total != null ? (b.total * 100) / denom : null;
        return `<tr>
          <td><strong>${esc(b.brand)}</strong></td>
          <td class="num">${b.models.filter(m => m.isRoot !== false).length}</td>
          <td class="num"><strong>${b.total == null ? '<span class="muted">—</span>' : fmt(b.total)}</strong></td>
          <td class="num">${sharePct == null ? '—' : `${sharePct.toFixed(1)}%`}</td>
          ${model.hasBaseline ? `<td class="num ${deltaClass(b.delta)}">${minutesSigned(b.delta)}</td><td class="num ${deltaClass(b.delta)}">${minutesPct(b.delta, b.baseTotal) || '—'}</td>` : ''}
        </tr>`;
      }).join('')}
      <tr class="is-total">
        <td>合计</td><td class="num">${model.modelRows.length}</td>
        <td class="num">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td>
        <td class="num">${denom ? '100.0%' : '—'}</td>
        ${model.hasBaseline ? `<td class="num ${deltaClass(model.grandDelta)}">${minutesSigned(model.grandDelta)}</td><td class="num ${deltaClass(model.grandDelta)}">${minutesPct(model.grandDelta, model.grandBase) || '—'}</td>` : ''}
      </tr>
    </tbody></table></div>`;
    slides.push({
      kind: 'content',
      body: slideHead('全盘总览与品牌结构', `计划周期：${minutesMonthRangeText(months)}`, '单位：辆')
        + kpiHtml
        + ((showHl || showBr) ? `<div class="slide-two-col${showHl && showBr ? '' : ' single'}">${hlHtml}${brHtml}</div>` : ''),
    });
  }

  // Slide 3: Top Adjustments
  if (model.sections.topChanges && model.hasBaseline && model.topChanges.length) {
    const html = slideHead('重点调量车型排行', `对比基准：${model.baselineLabel}`,
      `上调${model.upCount} · 下调${model.downCount} · 持平${model.flatCount}`)
      + `<div class="slide-table-box"><table class="minutes-table slide-table"><thead><tr>
          <th>车型</th><th class="num">基准合计</th><th class="num">本期合计</th><th class="num">净调整</th><th>主要变动月份</th>
        </tr></thead><tbody>
          ${model.topChanges.slice(0, 11).map(m => `<tr>
            <td><strong>${esc(m.label)}</strong></td>
            <td class="num">${m.baseTotal == null ? '<span class="muted">—</span>' : fmt(m.baseTotal)}</td>
            <td class="num"><strong>${m.total == null ? '<span class="muted">—</span>' : fmt(m.total)}</strong></td>
            <td class="num ${deltaClass(m.delta)}">${minutesSigned(m.delta)}</td>
            <td class="minutes-peak-list">${esc(m.peaks.map(pk => `${minutesMonthLabel(pk.month)} ${minutesSigned(pk.delta)}`).join('、') || '—')}</td>
          </tr>`).join('')}
        </tbody></table></div>`;
    slides.push({ kind: 'content', body: html });
  }

  // Slide 4+: Monthly SOP Plan Table (auto-paginated at 11 rows per slide)
  if (model.sections.monthlyTable && months.length) {
    const bodyRows = [];
    for (const b of model.brandRows) {
      bodyRows.push(`<tr class="is-brand"><td>${esc(b.brand)}</td>${months.map(m => `<td class="num">${b.monthly[m] == null ? '<span class="muted">—</span>' : fmt(b.monthly[m])}</td>`).join('')}<td class="num">${b.total == null ? '—' : fmt(b.total)}</td>${model.hasBaseline ? `<td class="num ${deltaClass(b.delta)}">${minutesSigned(b.delta)}</td>` : ''}</tr>`);
      for (const m of b.models) {
        bodyRows.push(`<tr><td class="slide-indent-1">${esc(m.model)}</td>${months.map(mo => `<td class="num">${m.monthly[mo] == null ? '<span class="muted">—</span>' : fmt(m.monthly[mo])}</td>`).join('')}<td class="num"><strong>${m.total == null ? '—' : fmt(m.total)}</strong></td>${model.hasBaseline ? `<td class="num ${deltaClass(m.delta)}">${minutesSigned(m.delta)}</td>` : ''}</tr>`);
        if (model.includeVersions) {
          for (const v of m.versions || []) {
            bodyRows.push(`<tr class="is-version"><td class="slide-indent-2">${esc(v.version)}</td>${months.map(mo => `<td class="num">${v.monthly[mo] == null ? '<span class="muted">—</span>' : fmt(v.monthly[mo])}</td>`).join('')}<td class="num">${v.total == null ? '—' : fmt(v.total)}</td>${model.hasBaseline ? `<td class="num ${deltaClass(v.delta)}">${minutesSigned(v.delta)}</td>` : ''}</tr>`);
          }
        }
      }
    }
    const totalRow = `<tr class="is-total"><td>合计</td>${model.grandMonths.map(v => `<td class="num">${v == null ? '—' : fmt(v)}</td>`).join('')}<td class="num">${model.grandTotal == null ? '—' : fmt(model.grandTotal)}</td>${model.hasBaseline ? `<td class="num ${deltaClass(model.grandDelta)}">${minutesSigned(model.grandDelta)}</td>` : ''}</tr>`;
    const perPage = 11;
    const chunks = [];
    for (let i = 0; i < bodyRows.length; i += perPage) chunks.push(bodyRows.slice(i, i + perPage));
    if (!chunks.length) chunks.push([]);
    if (chunks.at(-1).length < perPage) chunks.at(-1).push(totalRow);
    else chunks.push([totalRow]);

    const tHead = `<tr><th>品牌 / 车型${model.includeVersions ? ' / 版本' : ''}</th>${months.map(m => `<th class="num">${esc(minutesMonthLabel(m))}</th>`).join('')}<th class="num">合计</th>${model.hasBaseline ? '<th class="num">较基准</th>' : ''}</tr>`;
    chunks.forEach((chunk, cIdx) => {
      slides.push({
        kind: 'content',
        body: slideHead('分月SOP计划明细' + (cIdx > 0 ? '（续）' : ''), `覆盖周期：${minutesMonthRangeText(months)}`, `单位：辆 · ${cIdx + 1}/${chunks.length}`)
          + `<div class="slide-table-box"><table class="minutes-table slide-table slide-monthly-table"><thead>${tHead}</thead><tbody>${chunk.join('')}</tbody></table></div>`,
      });
    });
  }

  // Last Slide: Resolutions & Actions
  const hasRes = model.sections.resolutions && model.resolutions.length > 0;
  const hasAct = model.sections.actions && model.actions.length > 0;
  if (hasRes || hasAct) {
    const resHtml = !hasRes ? '' : `<div class="slide-callout">
      <div class="slide-callout-title">会议决议事项</div>
      <ol class="minutes-resolutions slide-resolutions">${model.resolutions.slice(0, 12).map((line, i) => `<li><span class="minutes-res-index">${i + 1}</span><span>${esc(line)}</span></li>`).join('')}</ol>
    </div>`;
    const actHtml = !hasAct ? '' : `<div class="slide-table-box"><table class="minutes-table slide-table"><thead><tr>
      <th>待办事项</th><th style="width:110px;">责任人</th><th style="width:105px;">截止日期</th>
    </tr></thead><tbody>
      ${model.actions.slice(0, 12).map(a => `<tr><td>${esc(a.task)}</td><td>${esc(a.owner)}</td><td>${esc(a.due)}</td></tr>`).join('')}
    </tbody></table></div>`;
    slides.push({
      kind: 'content',
      body: slideHead('会议决议与后续待办', `${model.period} · 第 ${model.meetingNo} 次`, model.levelLabel)
        + `<div class="slide-two-col${hasRes && hasAct ? '' : ' single'}">${resHtml}${actHtml}</div>`,
    });
  }

  const total = slides.length;
  const footLeft = [
    model.salesThrough ? `销量截至 ${model.salesThrough}` : '',
    model.planEndLabel ? `计划至 ${model.planEndLabel}` : '',
    model.scopeLabel || '',
  ].filter(Boolean).join(' · ');

  return `<div class="minutes-deck" role="region" aria-label="PPT 幻灯片预览（共 ${total} 页）">${slides.map((sl, i) => `
    <section class="minutes-slide ${themeCls} is-${sl.kind}" aria-label="第 ${i + 1} 页，共 ${total} 页">
      <div class="slide-canvas">${sl.body}</div>
      ${sl.kind === 'cover' ? '' : `<div class="slide-foot"><span>${esc(footLeft)}</span><strong>${String(i + 1).padStart(2, '0')} / ${String(total).padStart(2, '0')}</strong></div>`}
    </section>`).join('')}</div>`;
}

function serializeMinutesPayload(model) {
  return {
    theme: model.theme,
    title: model.title,
    levelLabel: model.levelLabel,
    period: model.period,
    meetingNo: model.meetingNo,
    meetingDate: model.meetingDate,
    host: model.host,
    author: model.author,
    scopeLabel: model.scopeLabel,
    periodMonths: model.periodMonths,
    brandRows: model.brandRows.map(b => ({
      brand: b.brand,
      monthly: b.monthly,
      total: b.total,
      baseTotal: b.baseTotal,
      delta: b.delta,
      models: b.models.map(m => ({
        brand: m.brand,
        model: m.model,
        label: m.label,
        isRoot: m.isRoot !== false,
        monthly: m.monthly,
        total: m.total,
        baseTotal: m.baseTotal,
        delta: m.delta,
        peaks: m.peaks || [],
        versions: (m.versions || []).map(v => ({
          version: v.version,
          monthly: v.monthly,
          total: v.total,
          delta: v.delta,
        })),
      })),
    })),
    modelCount: model.modelRows.length,
    grandMonths: model.grandMonths,
    grandTotal: model.grandTotal,
    grandBase: model.grandBase,
    grandDelta: model.grandDelta,
    hasBaseline: model.hasBaseline,
    baselineLabel: model.baselineLabel,
    upCount: model.upCount,
    downCount: model.downCount,
    flatCount: model.flatCount,
    missingModels: model.missingModels,
    lockRef: model.lockRef,
    topChanges: (model.topChanges || []).slice(0, 20).map(m => ({
      label: m.label,
      baseTotal: m.baseTotal,
      total: m.total,
      delta: m.delta,
      peaks: m.peaks || [],
    })),
    highlights: model.highlights || [],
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

async function exportMinutesOffice(model, format, btn = null) {
  const label = format === 'pptx' ? '导出 PPT (.pptx)' : '导出 Word (.docx)';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '正在生成…';
  }
  try {
    const response = await serviceFetch('/api/minutes/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ format, model: serializeMinutesPayload(model) }),
    });
    if (!response.ok) {
      let message = `${format === 'pptx' ? 'PPT' : 'Word'} 导出失败，请重试`;
      try { message = (await response.json()).error || message; } catch { /* ignore */ }
      throw new Error(message);
    }
    const blob = await response.blob();
    const safeName = (model.title || (format === 'pptx' ? '一级计委会会议纪要' : '三级计委会会议纪要')).replace(/[\\/:*?"<>|]+/g, '_');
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
      toast('已复制富文本纪要，可直接粘贴至 WeLink / Word / 邮件');
      return;
    } catch { /* Fall through to plain Markdown copy. */ }
  }
  const ok = await copyPlainText(md);
  toast(ok ? '当前环境不支持富文本剪贴板，已复制 Markdown' : '复制失败，请使用「导出 HTML」', !ok);
}

function downloadHtmlMinutes(model) {
  const html = renderMinutesDocument(model, { standalone: true });
  const name = (model.title || '计委会会议纪要').replace(/[\\/:*?"<>|]+/g, '_') + '.html';
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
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

function openMeetingMinutes(options = {}) {
  const isCommittee = options.source === 'committee';
  const draftCommittee = !isCommittee && typeof gridDraft !== 'undefined' ? gridDraft?.committee : null;
  const hasDraftEdits = !isCommittee && typeof gridDraft !== 'undefined' && gridDraft && gridMonthDrafts().size > 0;
  const savedTheme = readBrowserPreference(minutesThemeKey) === 'redhead' ? 'redhead' : 'executive';
  const savedHost = readBrowserPreference(minutesHostKey) || '';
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

  const defaultScope = isCommittee
    ? 'all'
    : (initialPreset === 'l3-word' ? (brand ? `brand:${brand}` : (brandPool[0] ? `brand:${brandPool[0]}` : 'current')) : 'all');

  const defaultBaseline = isCommittee
    ? 'none'
    : hasDraftEdits
      ? 'draft_baseline'
      : pickCommitteeBaseline(defaultLevel);

  const defaultPeriod = isCommittee
    ? (options.detail?.decision?.period || state.current_month)
    : (draftCommittee?.period || state.current_month);

  const defaultMeetingNo = isCommittee
    ? (options.detail?.decision?.meeting_no ?? 1)
    : (draftCommittee?.meeting_no || 1);

  const defaultDate = isCommittee
    ? (options.detail?.decision?.meeting_date || '')
    : (draftCommittee?.meeting_date || state?.now?.slice(0, 10) || new Date().toISOString().slice(0, 10));

  const config = {
    source: isCommittee ? 'committee' : 'planning',
    preset: initialPreset,
    mode: initialMode,
    detail: options.detail || null,
    combined: Boolean(options.combined),
    calendar: options.calendar || null,
    theme: savedTheme,
    title: '',
    level: defaultLevel,
    period: defaultPeriod,
    meetingNo: defaultMeetingNo,
    meetingDate: defaultDate,
    host: savedHost,
    brandScope: defaultScope,
    monthPreset: isCommittee ? 'm6_future' : (range === 'rolling' ? 'm6_future' : 'visible'),
    baseline: defaultBaseline,
    includeVersions: false,
    sections: {
      kpis: true,
      highlights: true,
      brandSummary: true,
      topChanges: true,
      monthlyTable: true,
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

  const scopeOptions = isCommittee
    ? [['all', '本次决议全部品牌'], ...brandPool.map(b => [`brand:${b}`, `仅 ${b}`])]
    : [['current', '当前页面筛选'], ['all', '全部品牌（含问界/尚界）'], ...brandPool.map(b => [`brand:${b}`, `仅 ${b}`])];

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
        <div class="minutes-theme-switch" role="group" aria-label="纪要版式">
          <button type="button" data-minutes-theme="executive" aria-pressed="${config.theme === 'executive'}">商务蓝白</button>
          <button type="button" data-minutes-theme="redhead" aria-pressed="${config.theme === 'redhead'}">红头公文</button>
        </div>
        <button type="button" class="button primary small" id="minutes-export-file">${config.mode === 'ppt' ? '导出 PPT (.pptx)' : '导出 Word (.docx)'}</button>
        <button type="button" class="button small" id="minutes-copy-rich">${config.mode === 'ppt' ? '复制摘要' : '复制富文本'}</button>
        <button type="button" class="button small" id="minutes-export-html">导出 HTML</button>
        <button type="button" class="button small" id="minutes-print">打印 / PDF</button>
      </div>
    </div>
    <div class="minutes-body">
      <aside class="minutes-config" aria-label="纪要配置">
        <fieldset class="minutes-fieldset"><legend>会议信息</legend>
          <label class="field">纪要标题（留空自动生成）<input type="text" id="min-title" maxlength="100" placeholder="自动按期次与级别命名"></label>
          <div class="field-row">
            <label class="field">会议级别<select id="min-level"${isCommittee ? ' disabled' : ''}>${[[1, '一级计委'], [2, '二级计委'], [3, '三级计委'], [0, 'SOP周例会']].map(([v, l]) => opt(String(v), l, String(config.level))).join('')}</select></label>
            <label class="field">会议次数<input type="number" id="min-no" min="1" step="1" value="${esc(config.meetingNo)}"${isCommittee ? ' disabled' : ''}></label>
          </div>
          <div class="field-row">
            <label class="field">会议期次<input type="month" id="min-period" value="${esc(config.period)}"${isCommittee ? ' disabled' : ''}></label>
            <label class="field">决议日期<input type="date" id="min-date" value="${esc(config.meetingDate)}"></label>
          </div>
          <label class="field">主持人 / 召集人<input type="text" id="min-host" maxlength="60" value="${esc(config.host)}" placeholder="可选，如：张三"></label>
        </fieldset>
        <fieldset class="minutes-fieldset"><legend>数据口径</legend>
          <label class="field">统计范围<select id="min-scope">${scopeOptions.map(([v, l]) => opt(v, l, config.brandScope)).join('')}</select></label>
          <label class="field">覆盖月份<select id="min-months">${monthOptions.map(([v, l]) => opt(v, l, config.monthPreset)).join('')}</select></label>
          <label class="field">对比基准<select id="min-baseline">${baselineOptions.map(([v, l]) => opt(v, l, config.baseline)).join('')}</select></label>
          <div class="minutes-check-list"><label><input type="checkbox" id="min-versions">分月表展开版本明细</label></div>
        </fieldset>
        <fieldset class="minutes-fieldset"><legend>展示板块</legend>
          <div class="minutes-check-list">
            <label><input type="checkbox" data-min-sec="kpis" checked>核心 KPI 卡片</label>
            <label><input type="checkbox" data-min-sec="highlights" checked>核心结论速览（自动生成）</label>
            <label><input type="checkbox" data-min-sec="brandSummary" checked>品牌汇总总览表</label>
            <label><input type="checkbox" data-min-sec="topChanges" checked>重点调量车型排行</label>
            <label><input type="checkbox" data-min-sec="monthlyTable" checked>分月 SOP 计划明细表</label>
          </div>
        </fieldset>
        <fieldset class="minutes-fieldset"><legend>补充决议与待办</legend>
          <label class="field">会议决议事项<textarea id="min-resolutions" placeholder="每行一条，例如：&#10;同意智界 R7 2027款 Q1 增产 1,200 辆&#10;享界 S9 保持现有锁单节奏"></textarea></label>
          <label class="field">后续待办事项<textarea id="min-actions" placeholder="每行一条，格式：事项 | 责任人 | 截止日期&#10;确认供应链产能 | 李四 | 2027-01-10"></textarea><span class="field-hint">支持用竖线「|」或制表符分隔责任人与截止日期。</span></label>
        </fieldset>
      </aside>
      <div class="minutes-stage" id="minutes-preview" aria-label="纪要预览"></div>
    </div>
  </div>`);

  const root = $('#meeting-minutes');
  const preview = $('#minutes-preview', root);
  const exportBtn = $('#minutes-export-file', root);
  const copyBtn = $('#minutes-copy-rich', root);
  let latestModel = null;

  const render = () => {
    latestModel = buildMinutesModel(config);
    preview.innerHTML = config.mode === 'ppt' ? renderMinutesDeck(latestModel) : renderMinutesDocument(latestModel);
    exportBtn.textContent = config.mode === 'ppt' ? '导出 PPT (.pptx)' : '导出 Word (.docx)';
    copyBtn.textContent = config.mode === 'ppt' ? '复制摘要' : '复制富文本';
  };

  const syncPresetButtons = () => {
    $$('[data-minutes-preset]', root).forEach(other =>
      other.setAttribute('aria-pressed', String(other.dataset.minutesPreset === config.preset))
    );
  };

  $$('[data-minutes-preset]', root).forEach(btn => {
    btn.onclick = () => {
      const key = btn.dataset.minutesPreset;
      const spec = minutesPresets[key];
      if (!spec || key === config.preset) return;
      config.preset = key;
      config.mode = spec.mode;
      writeBrowserPreference(minutesPresetKey, key);
      syncPresetButtons();
      if (!isCommittee) {
        config.level = spec.level;
        if (key === 'l3-word') {
          if (!config.brandScope.startsWith('brand:')) {
            config.brandScope = brand ? `brand:${brand}` : (brandPool[0] ? `brand:${brandPool[0]}` : 'current');
          }
        } else {
          config.brandScope = 'all';
        }
        if (!hasDraftEdits && state?.committee?.amounts?.some(r => Number(r.level) === spec.level)) {
          config.baseline = `committee:${spec.level}`;
        }
        $('#min-level', root).value = String(config.level);
        $('#min-scope', root).value = config.brandScope;
        $('#min-baseline', root).value = config.baseline;
      }
      render();
      preview.scrollTop = 0;
    };
  });

  $$('[data-minutes-theme]', root).forEach(btn => {
    btn.onclick = () => {
      config.theme = btn.dataset.minutesTheme;
      writeBrowserPreference(minutesThemeKey, config.theme);
      $$('[data-minutes-theme]', root).forEach(other => other.setAttribute('aria-pressed', String(other === btn)));
      render();
    };
  });

  $('#min-title', root).oninput = e => { config.title = e.target.value; render(); };
  $('#min-level', root).onchange = e => {
    const level = Number(e.target.value);
    config.level = level;
    if ([1, 2, 3].includes(level)) {
      const key = minutesPresetForLevel(level);
      config.preset = key;
      config.mode = minutesPresets[key].mode;
      syncPresetButtons();
    }
    render();
  };
  $('#min-no', root).oninput = e => { const n = Number(e.target.value); config.meetingNo = n >= 1 ? Math.floor(n) : 1; render(); };
  $('#min-period', root).onchange = e => { config.period = e.target.value || state.current_month; render(); };
  $('#min-date', root).onchange = e => { config.meetingDate = e.target.value; render(); };
  $('#min-host', root).oninput = e => { config.host = e.target.value; writeBrowserPreference(minutesHostKey, config.host); render(); };
  $('#min-scope', root).onchange = e => { config.brandScope = e.target.value; render(); };
  $('#min-months', root).onchange = e => { config.monthPreset = e.target.value; render(); };
  $('#min-baseline', root).onchange = e => { config.baseline = e.target.value; render(); };
  $('#min-versions', root).onchange = e => { config.includeVersions = e.target.checked; render(); };
  $$('[data-min-sec]', root).forEach(box => {
    box.onchange = () => { config.sections[box.dataset.minSec] = box.checked; render(); };
  });
  $('#min-resolutions', root).oninput = e => { config.resolutionsText = e.target.value; render(); };
  $('#min-actions', root).oninput = e => { config.actionsText = e.target.value; render(); };

  exportBtn.onclick = () => exportMinutesOffice(latestModel, config.mode === 'ppt' ? 'pptx' : 'docx', exportBtn);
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

  render();
}
