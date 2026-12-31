// Dual overview-style trend charts (留存大定趋势 on left, 交车锁单趋势 on right)
// plus dimension switching (版本/动力/电池包/外观/内饰/轮毂等) and monthly stock panel.
// Visual geometry, pastel palette, total line, red labels and tooltip match 订单分析 订单总览 1:1.
const mountOrderTrend = (() => {
  let cached;
  let tooltipEl;
  const grainPref = 'sop-order-trend-grain';
  const orderDimPref = 'sop-order-trend-dim-orders';
  const orderCombinedDimPref = 'sop-order-trend-dim-orders-combined';
  const lockDimPref = 'sop-order-trend-dim-locks';
  const annPref = 'sop-order-trend-annotations';
  const grainNames = { day: '日', week: '周', month: '月' };
  const grainTitles = { day: '日度', week: '周度', month: '月度' };
  const stackedTrendPalette = ['#FFF2CC', '#E2F0D9', '#C8E8E8', '#A8D8EA', '#A0C1E8', '#DCC5ED', '#F0C8C8', '#F8D8B0'];
  const LABEL_SCALE_HEADROOM = 1.18;
  const DAY_MS = 86400000;
  const norm = x => String(x || '').normalize('NFKC').replace(/\s+/g, '').replace(/(总计|汇总|合计)$/, '').toLowerCase();
  const fmtNum = v => (typeof v === 'number' && Number.isFinite(v) ? new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(v) : String(v ?? ''));
  const chartMax = values => Math.max(...values.map(v => Number(v || 0)), 1) * LABEL_SCALE_HEADROOM;
  const stackedBarWidth = step => Math.min(42, step * 0.58);
  const pad2 = v => String(v).padStart(2, '0');
  const padYear = v => String(v).padStart(4, '0');

  // Ported 1:1 from 订单分析/templates/trend_annotations.js, extended to match both YYYY-WNN and YY-WKNN weekly keys.
  function annDateKey(value, grain) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return '';
    const day = new Date(value + 'T00:00:00Z');
    if (!Number.isFinite(day.getTime()) || day.toISOString().slice(0, 10) !== value) return '';
    if (grain === 'day') return value;
    if (grain === 'month') return value.slice(0, 7);
    if (grain !== 'week') return '';
    day.setUTCDate(day.getUTCDate() + 4 - (day.getUTCDay() || 7));
    const year = day.getUTCFullYear();
    const firstDay = new Date(0);
    firstDay.setUTCFullYear(year, 0, 1);
    const week = Math.floor((day - firstDay) / (7 * DAY_MS)) + 1;
    return padYear(year) + '-W' + pad2(week);
  }

  function annPeriodKey(period, grain) {
    const value = String(period ?? '').trim();
    if (grain === 'day') return annDateKey(value, 'day');
    if (grain === 'week') {
      const match = /^(\d{2}|\d{4})-?W(?:K)?(\d{1,2})$/i.exec(value);
      if (!match || +match[2] < 1 || +match[2] > 53) return '';
      return (match[1].length === 2 ? '20' : '') + match[1] + '-W' + pad2(match[2]);
    }
    if (grain === 'month') {
      const match = /^(\d{2}|\d{4})[-/.年](\d{1,2})月?$/.exec(value);
      if (!match || +match[2] < 1 || +match[2] > 12) return '';
      return (match[1].length === 2 ? '20' : '') + match[1] + '-' + pad2(match[2]);
    }
    return '';
  }

  let measureCtx;
  function measureLabel(text) {
    const fontSize = 12;
    if (typeof document !== 'undefined' && typeof getComputedStyle === 'function' && document.createElement) {
      try {
        if (!measureCtx) {
          const canvas = document.createElement('canvas');
          if (canvas?.getContext) measureCtx = canvas.getContext('2d');
        }
        if (measureCtx) {
          measureCtx.font = `650 ${fontSize}px ${getComputedStyle(document.body).fontFamily}`;
          return Math.ceil(measureCtx.measureText(text).width);
        }
      } catch { /* Fallback to character-width heuristic in non-canvas environments. */ }
    }
    return Array.from(text).reduce((w, ch) => w + (ch.codePointAt(0) > 127 ? fontSize : fontSize * 2 / 3), 0);
  }

  function compactAnnLabel(events, available) {
    if (events.length > 1) {
      const count = String(events.length);
      return [count + '条', count].find(lbl => measureLabel(lbl) <= available) || '·';
    }
    const text = events[0].text.trim().replace(/\s+/g, ' ');
    if (events[0].source === 'stage') {
      const stage = text.match(/(小订开始|大定开始|首销结束)$/)?.[1];
      if (stage) {
        const year = text.match(/\b(20\d{2})(?!\d)/);
        const model = year && text.slice(0, year.index).match(/[A-Za-z][A-Za-z0-9&/+.-]*\d[A-Za-z0-9&/+.-]*/);
        const name = model ? model[0] + ' ' + year[1] : '';
        const candidates = name ? [name + ' ' + stage, name + ' ' + stage.slice(0, 2), stage, stage.slice(0, 2)] : [text, stage, stage.slice(0, 2)];
        return candidates.find(lbl => measureLabel(lbl) <= available) || '·';
      }
    }
    if (measureLabel(text) <= available) return text;
    let suffix = '';
    for (const ch of Array.from(text).reverse()) {
      if (measureLabel(ch + suffix) > available) break;
      suffix = ch + suffix;
    }
    return suffix || '·';
  }

  function renderAnnotationsSvg(notes, periods, grain, { left, step, width, anchorYs }) {
    const groups = new Map();
    for (const note of notes || []) {
      const key = annDateKey(note?.date, grain);
      const text = typeof note?.text === 'string' ? note.text.trim() : '';
      if (!key || !text) continue;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({ date: note.date, text, source: note.source });
    }
    if (!groups.size) return '';

    const top = 4;
    const gap = 6;
    const paddingX = 4;
    const markerHeight = 20;
    const stemLength = 4;
    const markerGap = 6;
    const markers = [];
    const seen = new Set();
    periods.forEach((period, index) => {
      const key = annPeriodKey(period, grain);
      const events = groups.get(key);
      if (!events || seen.has(key)) return;
      seen.add(key);
      events.sort((a, b) => a.date.localeCompare(b.date));
      markers.push({
        key,
        events,
        index,
        x: left + (index + 0.5) * step,
        anchorY: Number.isFinite(anchorYs?.[index]) ? Number(anchorYs[index]) : 44,
        description: events.map(ev => `${ev.date} ${ev.text}`).join('\n'),
      });
    });
    if (!markers.length) return '';

    markers.forEach((marker, idx) => {
      const prev = markers[idx - 1];
      const next = markers[idx + 1];
      const dist = Math.min(prev ? marker.x - prev.x : Infinity, next ? next.x - marker.x : Infinity);
      const spacingW = Number.isFinite(dist) ? dist - gap : Infinity;
      const edgeW = 2 * Math.min(marker.x - 4, width - 4 - marker.x);
      const limit = marker.events.length === 1 && marker.events[0].source === 'stage' ? 160 : 120;
      const maxW = Math.max(14, Math.min(limit, edgeW, spacingW));
      const label = compactAnnLabel(marker.events, maxW - 2 * paddingX);
      const boxWidth = Math.max(14, Math.min(maxW, measureLabel(label) + paddingX * 2));
      const boxX = Math.max(4, Math.min(marker.x - boxWidth / 2, width - boxWidth - 4));
      const boxY = Math.max(top, marker.anchorY - markerGap - stemLength - markerHeight);
      const stemStart = boxY + markerHeight;
      const stemEnd = Math.max(stemStart, marker.anchorY - markerGap);
      Object.assign(marker, { label, boxX, boxWidth, boxY, stemStart, stemEnd });
    });

    const stems = markers.map(({ x, stemStart, stemEnd }) => {
      const tip = stemEnd + 3;
      return `<line class="trend-annotation-stem" x1="${x}" x2="${x}" y1="${stemStart}" y2="${stemEnd}"/>`
        + `<path class="trend-annotation-tip" d="M ${x - 3} ${tip} h 6 l -3 3 Z"/>`;
    }).join('');
    const labels = markers.map(({ key, boxX, boxWidth, boxY, label, description }) => {
      const a11y = esc(description);
      const center = boxX + boxWidth / 2;
      return `<g class="trend-annotation" data-annotation-period="${esc(key)}" tabindex="0" role="img" aria-label="${a11y}">`
        + `<title>${a11y}</title>`
        + `<rect class="trend-annotation-box" x="${boxX}" y="${boxY}" width="${boxWidth}" height="${markerHeight}" rx="10"/>`
        + `<text class="trend-annotation-label" x="${center}" y="${boxY + markerHeight / 2}" text-anchor="middle" dominant-baseline="central">${esc(label)}</text></g>`;
    }).join('');
    return `<g aria-hidden="true">${stems}</g>${labels}`;
  }

  function annotationScopes(subjectId, subjects) {
    const list = Array.isArray(subjects) ? subjects : [];
    const byId = new Map(list.map(s => [s.id, s]));
    const byName = new Map(list.map(s => [s.name, s]));
    const result = new Set(['*', ...list.filter(s => s.type === 'group').map(s => s.id)]);
    let cur = byId.get(subjectId);
    const seen = new Set();
    while (cur && !seen.has(cur.id)) {
      seen.add(cur.id);
      result.add(cur.id);
      cur = byId.get(cur.parent) || byName.get(cur.parent);
    }
    return result;
  }

  function mergeNotes(list) {
    const seen = new Set();
    const out = [];
    for (const item of list) {
      const day = typeof item?.date === 'string' ? item.date.trim() : '';
      const text = typeof item?.text === 'string' ? item.text.trim() : '';
      if (!day || !text) continue;
      const source = item.source === 'stage' ? 'stage' : 'user';
      const key = `${day}\t${text}\t${source}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ date: day, text, source });
    }
    return out.sort((a, b) => a.date.localeCompare(b.date) || a.source.localeCompare(b.source));
  }

  function avoidLabelY(baseY, occupied = [], minY = 12, maxY = 280, gap = 14) {
    let y = Math.min(Math.max(baseY, minY), maxY);
    for (let attempt = 0; attempt < occupied.length * 2 + 2; attempt++) {
      const conflict = occupied.find(value => Math.abs(value - y) < gap);
      if (conflict == null) break;
      const above = conflict - gap;
      const below = conflict + gap;
      y = above >= minY ? above : Math.min(below, maxY);
    }
    return Math.min(Math.max(y, minY), maxY);
  }

  function trimLeadingZero(data) {
    if (!data?.periods?.length) return data;
    const first = (data.totals || []).findIndex(v => Number.isFinite(Number(v)) && Number(v) !== 0);
    if (first < 0) return { ...data, periods: [], totals: [], series: [] };
    if (first === 0) return data;
    return {
      ...data,
      periods: data.periods.slice(first),
      totals: data.totals.slice(first),
      series: (data.series || []).map(s => ({ ...s, values: (s.values || []).slice(first) })),
    };
  }

  function renderStackedTrendSvg(data, title, opts = {}) {
    if (!data?.periods?.length) {
      return '<div class="trend-empty">暂无可绘制数据</div>';
    }
    const periods = data.periods;
    const series = data.series || [];
    const totals = data.totals || [];
    const trendLine = stackedTrendPalette[4];
    const seriesFill = idx => stackedTrendPalette[idx % stackedTrendPalette.length];
    const maxTotal = chartMax(totals);
    const labelMax = Math.max(...periods.map(p => String(p || '').length), 1);
    const left = 52;
    const bottom = 307;
    const plotH = 273;
    const step = Math.max(42, Math.min(labelMax * 4.8, 90));
    const W = Math.max(380, periods.length * step + 50);
    const H = Math.max(360, bottom + Math.min(labelMax * 4.2, 80) + 14);
    const barW = stackedBarWidth(step);

    const occupiedYs = periods.map((_, i) => [bottom - Number(totals[i] || 0) / maxTotal * plotH]);
    const barTops = [];
    const values = totals.map((val, i) => {
      const baseY = bottom - Number(val || 0) / maxTotal * plotH - 10;
      const labelY = avoidLabelY(baseY, occupiedYs[i], 12, bottom - 8, 15);
      occupiedYs[i].push(labelY);
      return `<text class="chart-data-label total-label" x="${left + i * step + step / 2}" y="${labelY}" text-anchor="middle">${fmtNum(val)}</text>`;
    }).join('');

    const bars = periods.map((period, i) => {
      const rates = series.map(item => Math.max(0, Number(item.values?.[i] || 0)));
      const stackHeight = rates.reduce((sum, r) => sum + r, 0) * plotH;
      const totalY = bottom - Number(totals[i] || 0) / maxTotal * plotH;
      let y = bottom - stackHeight;
      barTops.push(Math.min(series.length ? y : totalY, totalY));
      const stacks = series.map((item, sIdx) => {
        const rate = rates[sIdx];
        const height = rate * plotH;
        const segmentY = y;
        y += height;
        if (!rate) return '';
        const labelY = avoidLabelY(segmentY + height / 2, occupiedYs[i], 12, bottom - 4, 15);
        occupiedYs[i].push(labelY);
        return `<rect x="${left + i * step + (step - barW) / 2}" y="${segmentY}" width="${barW}" height="${height}" fill="${seriesFill(sIdx)}"/><text class="chart-data-label stack-segment-label" x="${left + i * step + step / 2}" y="${labelY}" text-anchor="middle">${(rate * 100).toFixed(0)}%</text>`;
      }).join('');
      const lx = left + i * step + step - 2;
      const ly = bottom + 13;
      return `${stacks}<text x="${lx}" y="${ly}" text-anchor="end" transform="rotate(-40 ${lx} ${ly})" font-size="12" fill="var(--muted)">${esc(period)}</text>`;
    }).join('');

    const points = totals.map((val, i) => `${left + i * step + step / 2},${bottom - Number(val || 0) / maxTotal * plotH}`).join(' ');
    const hits = periods.map((period, i) => {
      const details = [
        String(period),
        '总计\t' + fmtNum(totals[i]),
        ...series.map(item => `${item.name}\t${(Math.max(0, Number(item.values?.[i] || 0)) * 100).toFixed(1)}%`),
      ];
      return `<rect class="trend-period-hit" data-trend-period="${esc(period)}" x="${left + i * step}" y="0" width="${step}" height="${bottom}" fill="transparent" tabindex="0" role="img" aria-label="${esc(details.join('\n'))}"/>`;
    }).join('');

    const annSvg = opts.showAnnotations && opts.annotations?.length
      ? renderAnnotationsSvg(opts.annotations, periods, opts.grain, { left, step, width: W, anchorYs: barTops })
      : '';
    const legend = series.map((item, idx) => `<span><i style="background:${seriesFill(idx)}"></i>${esc(item.name)}</span>`).join('')
      + '<span><i class="line-key"></i>总计</span>';
    return `<div class="stacked-chart" style="--trend-plot-height:${H}px" aria-label="${esc(title)}"><svg viewBox="0 0 ${W} ${H}" style="width:${W}px;height:${H}px"><g><line x1="${left}" y1="${bottom}" x2="${W - 20}" y2="${bottom}" stroke="#e6ebf1"/>${bars}<polyline points="${points}" fill="none" stroke="${trendLine}" stroke-width="2.5"/>${values}${hits}</g>${annSvg}</svg></div><div class="legend trend-legend">${legend}</div>`;
  }

  async function orderJson(path) {
    const url = new URL('../orderiq/api/' + path, document.baseURI);
    const response = await fetch(url, { signal: AbortSignal.timeout(8000) });
    if (!response.ok) throw new Error('订单分析暂不可用');
    return response.json();
  }

  function unpackOverview(board, isAggregate = false) {
    const read = x => (board.format === 'shared-v1' && Number.isInteger(x?.$shared) ? board.pool[x.$shared] : x);
    const views = read((board.root || board).views);
    const orders = {};
    const locks = {};
    for (const key of Object.keys(grainNames)) {
      const view = read(views?.[key]);
      if (!view) continue;
      const pages = read(view.pages);
      const pageObj = read(pages?.[view.default_period] || Object.values(pages || {})[0]);
      const sections = (read(pageObj?.sections) || []).map(read);
      for (const [suffix, bucket] of [['留存大定趋势', orders], ['交车锁单趋势', locks]]) {
        const sec = sections.find(s => s.kind === 'stacked_trend' && String(s.title || '').endsWith(suffix));
        const data = read(sec?.data);
        if (!data) continue;
        const periods = read(data.periods);
        const totals = read(data.totals);
        if (periods?.length && totals?.length === periods.length) {
          const series = (read(data.series) || []).map(read).map(s => ({ name: s.name, values: read(s.values) || [] }));
          const dimName = suffix === '交车锁单趋势'
            ? '动力'
            : ((isAggregate || sec?.meta === '分代际留存大定占比') ? '代际' : '版本');
          bucket[key] = { periods, totals, by_dimension: { [dimName]: series } };
        }
      }
    }
    return { orders, locks };
  }

  async function loadDualTrend(ps, focusOverride) {
    const first = ps[0];
    const summary = !focusOverride ? ps.find(p => p.summary_generation)?.summary_generation : null;
    const memberGens = summary && typeof childProducts === 'function'
      ? [...new Set(childProducts(ps).flatMap(productGenerations).filter(Boolean))]
      : [];
    const primaryGen = focusOverride?.generation
      || summary
      || [...new Set(ps.flatMap(productGenerations).filter(Boolean))][0]
      || `${first.brand} ${first.model}`;
    const result = {
      subject: primaryGen,
      is_combined: Boolean(summary),
      dimensions: [],
      default_dimension: '',
      orders_dimensions: [],
      orders_default_dimension: '',
      locks_dimensions: [],
      locks_default_dimension: '',
      orders: {},
      locks: {},
      annotations: [],
    };
    const rawNotes = [];

    // 1. Primary source: contract 2.0 SQLite via /api/order-trend (both orders & locks, all dimensions, local annotations).
    try {
      const params = new URLSearchParams({ generation: primaryGen });
      if (memberGens.length) params.set('members', memberGens.join(','));
      const local = await api('/api/order-trend?' + params);
      if (local && (Object.keys(local.orders || {}).length || Object.keys(local.locks || {}).length)) {
        result.subject = local.subject || primaryGen;
        if (typeof local.is_combined === 'boolean') result.is_combined = local.is_combined;
        result.dimensions = local.dimensions || [];
        result.default_dimension = local.default_dimension || result.dimensions[0] || '';
        result.orders_dimensions = local.orders_dimensions?.length ? local.orders_dimensions : result.dimensions;
        result.orders_default_dimension = local.orders_default_dimension
          || (result.is_combined && result.orders_dimensions.includes('代际') ? '代际' : (result.default_dimension || result.orders_dimensions[0] || ''));
        result.locks_dimensions = local.locks_dimensions?.length ? local.locks_dimensions : result.dimensions;
        result.locks_default_dimension = local.locks_default_dimension
          || (result.locks_dimensions.includes('动力') ? '动力' : (result.default_dimension || result.locks_dimensions[0] || ''));
        result.orders = local.orders || {};
        result.locks = local.locks || {};
      }
      if (Array.isArray(local?.stage_annotations)) {
        for (const item of local.stage_annotations) rawNotes.push({ date: item.date, text: item.text, source: 'stage' });
      }
      if (Array.isArray(local?.annotations)) {
        for (const item of local.annotations) rawNotes.push({ date: item.date, text: item.text, source: 'user' });
      }
    } catch { /* Fallback to orderiq API or lock-trend below. */ }

    // 2. Portal orderiq API: fill missing orders/locks and merge live shared + stage annotations.
    const candidates = [primaryGen, summary, `${first.brand} ${first.model}`].filter(Boolean);
    try {
      const [catalogRes, annRes] = await Promise.allSettled([
        orderJson('catalog'),
        orderJson('annotations'),
      ]);
      const catalog = catalogRes.status === 'fulfilled' ? catalogRes.value : null;
      const subjects = catalog?.subjects || [];
      const eligible = subjects.filter(s => s.type === 'generation' && s.modules?.includes('overview'));
      const match = candidates.map(name => eligible.find(s => norm(s.name) === norm(name))).find(Boolean)
        || candidates.map(name => subjects.find(s => s.type === 'generation' && norm(s.name) === norm(name))).find(Boolean);
      if (match) {
        if (match.is_aggregate) result.is_combined = true;
        if (Array.isArray(match.stage_annotations)) {
          for (const item of match.stage_annotations) rawNotes.push({ date: item.date, text: item.text, source: 'stage' });
        }
        if (annRes.status === 'fulfilled' && Array.isArray(annRes.value?.entries)) {
          const scopes = annotationScopes(match.id, subjects);
          for (const entry of annRes.value.entries) {
            if (scopes.has(entry.subject)) rawNotes.push({ date: entry.date, text: entry.text, source: 'user' });
          }
        }
        if ((!Object.keys(result.orders).length || !Object.keys(result.locks).length) && match.modules?.includes('overview')) {
          const query = new URLSearchParams({ dataset: catalog.dataset_id, subject: match.id, module: 'overview' });
          const unpacked = unpackOverview(await orderJson('dashboard?' + query), Boolean(match.is_aggregate));
          for (const g of Object.keys(grainNames)) {
            if (!result.orders[g] && unpacked.orders[g]) result.orders[g] = unpacked.orders[g];
            if (!result.locks[g] && unpacked.locks[g]) result.locks[g] = unpacked.locks[g];
          }
          if (!result.orders_dimensions.length && Object.keys(result.orders).length) {
            const firstOrder = Object.values(result.orders)[0];
            result.orders_dimensions = Object.keys(firstOrder.by_dimension || {});
            result.orders_default_dimension = result.orders_dimensions[0] || (match.is_aggregate ? '代际' : '版本');
          }
          if (!result.locks_dimensions.length && Object.keys(result.locks).length) {
            const firstLock = Object.values(result.locks)[0];
            result.locks_dimensions = Object.keys(firstLock.by_dimension || {});
            result.locks_default_dimension = result.locks_dimensions[0] || '动力';
          }
          if (!result.dimensions.length) {
            result.dimensions = [...new Set([...result.orders_dimensions, ...result.locks_dimensions])];
            result.default_dimension = result.orders_default_dimension || result.locks_default_dimension || '';
          }
        }
      }
    } catch { /* Continue to lock-trend fallback. */ }

    result.annotations = mergeNotes(rawNotes);

    // 3. Fallback for locks only: /api/lock-trend + state.model_sales.
    if (!Object.keys(result.locks).length || !result.locks.day || !result.locks.week || !result.locks.month) {
      try {
        const localLock = await api('/api/lock-trend?generation=' + encodeURIComponent(primaryGen));
        for (const g of Object.keys(grainNames)) {
          if (!result.locks[g] && localLock?.[g]?.periods?.length) {
            result.locks[g] = { periods: localLock[g].periods, totals: localLock[g].totals, by_dimension: {} };
          }
        }
      } catch { /* Optional fallback. */ }
      if (!result.locks.month) {
        const months = [...new Set(allModelSales().filter(r => r.metric === 'locked_orders').map(r => r.month))].sort();
        const entries = months.map(m => [m, sumSales(ps, m, salesIndex, true).value]).filter(([, v]) => v != null);
        if (entries.length) {
          result.locks.month = { periods: entries.map(r => r[0]), totals: entries.map(r => r[1]), by_dimension: {} };
        }
      }
    }

    return result;
  }

  function seriesForBlock(block, dim, preferredDefault = '版本') {
    if (!block?.periods?.length) return null;
    const byDim = block.by_dimension || {};
    const dimKeys = Object.keys(byDim);
    const chosen = dim && byDim[dim] ? dim : (preferredDefault && byDim[preferredDefault] ? preferredDefault : dimKeys[0]);
    return {
      periods: block.periods,
      totals: block.totals,
      series: chosen ? (byDim[chosen] || []) : [],
    };
  }

  function stockRowsFor(ps, focusOverride) {
    const metrics = (state.plan_metrics || []).filter(r => r.metric === 'monthly_stock');
    if (!metrics.length) return [];
    const targetNames = new Set();
    const normKey = (b, m) => JSON.stringify([norm(b), norm(m)]);
    if (focusOverride?.label) {
      targetNames.add(normKey(focusOverride.brand, focusOverride.label));
    } else {
      for (const p of ps) targetNames.add(normKey(p.brand, p.model));
      const summary = ps.find(p => p.summary_generation)?.summary_generation;
      if (summary && typeof childProducts === 'function') {
        for (const child of childProducts(ps)) targetNames.add(normKey(child.brand, child.model));
      }
    }
    return metrics.filter(r => targetNames.has(normKey(r.brand, r.model))).sort((a, b) => String(a.month).localeCompare(String(b.month)));
  }

  function renderStockPanel(ps, focusOverride) {
    const rows = stockRowsFor(ps, focusOverride);
    if (!rows.length) {
      return `<section class="card model-stock-card"><div class="stock-head"><h2>库存情况</h2><span class="stock-note">月末库存</span></div><div class="trend-empty compact">暂无该车型月末库存记录（无单库存报表待接入）</div></section>`;
    }
    // Aggregate by month when multiple member models match a summary parent.
    const byMonth = new Map();
    const versionNames = new Map();
    for (const row of rows) {
      if (!byMonth.has(row.month)) byMonth.set(row.month, { total: null, versions: new Map() });
      const entry = byMonth.get(row.month);
      if (row.quantity != null && Number.isFinite(Number(row.quantity))) {
        entry.total = (entry.total ?? 0) + Number(row.quantity);
      }
      if (row.versions && typeof row.versions === 'object') {
        for (const [pid, qty] of Object.entries(row.versions)) {
          if (qty == null || !Number.isFinite(Number(qty))) continue;
          const prod = allProducts().find(p => p.id === pid);
          const label = prod ? prod.version : pid;
          versionNames.set(pid, label);
          entry.versions.set(pid, (entry.versions.get(pid) ?? 0) + Number(qty));
        }
      }
    }
    const months = [...byMonth.keys()].sort();
    const latestMonth = months.at(-1);
    const prevMonth = months.length >= 2 ? months.at(-2) : null;
    const latestVal = byMonth.get(latestMonth)?.total;
    const prevVal = prevMonth ? byMonth.get(prevMonth)?.total : null;
    const mom = latestVal != null && prevVal != null ? latestVal - prevVal : null;
    const momBadge = mom == null
      ? ''
      : `<span class="stock-mom ${mom > 0 ? 'up' : mom < 0 ? 'down' : 'flat'}">较${shortMonth(prevMonth)} ${mom > 0 ? '+' : ''}${fmtNum(mom)}</span>`;
    const versionIds = [...versionNames.keys()];

    return `<section class="card model-stock-card">
      <div class="stock-head">
        <h2>库存情况</h2>
        <span class="stock-note">月末库存 · 单位：辆</span>
        <div class="stock-summary">
          <span>最新 ${shortMonth(latestMonth)} <strong>${latestVal == null ? '—' : fmtNum(latestVal)}</strong></span>
          ${momBadge}
        </div>
      </div>
      <div class="table-scroll stock-table-scroll"><table class="detail-table stock-table">
        <thead><tr><th>口径</th>${months.map(m => `<th class="num">${shortMonth(m)}</th>`).join('')}</tr></thead>
        <tbody>
          <tr class="stock-total-row"><td>车型库存</td>${months.map(m => `<td class="num"><strong>${byMonth.get(m).total == null ? '—' : fmtNum(byMonth.get(m).total)}</strong></td>`).join('')}</tr>
          ${versionIds.map(pid => `<tr><td>${esc(versionNames.get(pid))}</td>${months.map(m => {
            const v = byMonth.get(m).versions.get(pid);
            return `<td class="num">${v == null ? '—' : fmtNum(v)}</td>`;
          }).join('')}</tr>`).join('')}
        </tbody>
      </table></div>
    </section>`;
  }

  function ensureTooltip() {
    if (tooltipEl?.isConnected) return tooltipEl;
    if (!document.createElement || !document.body?.append) return null;
    tooltipEl = document.createElement('div');
    tooltipEl.className = 'order-trend-tooltip';
    tooltipEl.hidden = true;
    tooltipEl.setAttribute('role', 'tooltip');
    document.body.append(tooltipEl);
    return tooltipEl;
  }

  function hideTooltip() {
    if (tooltipEl) tooltipEl.hidden = true;
  }

  function showTooltip(target) {
    const tip = ensureTooltip();
    if (!tip || !target?.getAttribute) return;
    const raw = target.getAttribute('aria-label') || '';
    if (!raw) return;
    const isAnn = target.classList?.contains('trend-annotation') || String(target.getAttribute('class') || '').includes('trend-annotation');
    tip.classList?.toggle('is-annotation', !!isAnn);
    if (isAnn) {
      tip.innerHTML = esc(raw);
    } else {
      const [heading, ...metrics] = raw.split('\n');
      const cells = metrics.map(line => {
        const [name, val] = line.split('\t');
        return `<dt>${esc(name)}</dt><dd>${esc(val ?? '')}</dd>`;
      }).join('');
      tip.innerHTML = `<strong>${esc(heading)}</strong><dl>${cells}</dl>`;
    }
    tip.hidden = false;
    const box = target.getBoundingClientRect();
    const tBox = tip.getBoundingClientRect();
    const vw = typeof innerWidth === 'number' ? innerWidth : 1200;
    const vh = typeof innerHeight === 'number' ? innerHeight : 800;
    const right = box.right + 6;
    const left = right + tBox.width <= vw - 12 ? right : Math.max(12, box.left - tBox.width - 6);
    const top = Math.max(12, Math.min(box.top, vh - tBox.height - 12));
    tip.style.left = left + 'px';
    tip.style.top = top + 'px';
  }

  return function (ps, focusOverride = null) {
    const app = document.querySelector('#app');
    if (!app?.insertAdjacentHTML) return;
    const first = ps[0];
    const displayModel = focusOverride?.label || first.model;
    const cacheKey = JSON.stringify([modelGroupKey(first), focusOverride?.generation || '']);
    if (cached?.key !== cacheKey || cached.state !== state || Date.now() - cached.at > 60000) {
      cached = {
        key: cacheKey,
        state,
        at: Date.now(),
        request: loadDualTrend(state.products.filter(p => modelGroupKey(p) === modelGroupKey(first)), focusOverride),
      };
    }

    const preferredGrain = readBrowserPreference(grainPref);
    let grain = Object.hasOwn(grainNames, preferredGrain) ? preferredGrain : 'week';
    let orderDim = '';
    let lockDim = '';
    let isCombinedOrders = !focusOverride && ps.some(p => p.summary_generation);
    let showAnnotations = readBrowserPreference(annPref) !== '0';
    let loaded = null;

    const byBrand = new Map();
    let totalChoices = 0;
    if (!gridDraft) {
      const seenGroups = new Set();
      for (const p of products({ applyFilters: false })) {
        const gKey = modelGroupKey(p);
        if (seenGroups.has(gKey) || rowHidden('model', gKey)) continue;
        seenGroups.add(gKey);
        if (!byBrand.has(p.brand)) byBrand.set(p.brand, []);
        byBrand.get(p.brand).push(p.model);
        totalChoices++;
      }
    }
    const currentValue = `${first.brand}\t${first.model}`;
    const hasCurrent = byBrand.get(first.brand)?.includes(first.model);
    const pickerOptions = byBrand.size > 1
      ? [...byBrand.entries()].map(([b, models]) => `<optgroup label="${esc(b)}">${models.map(m => opt(`${b}\t${m}`, `${b} ${m}`, currentValue)).join('')}</optgroup>`).join('')
      : [...byBrand.entries()].flatMap(([b, models]) => models.map(m => opt(`${b}\t${m}`, `${b} ${m}`, currentValue))).join('');
    const picker = totalChoices > 1 && hasCurrent
      ? `<select data-trend-model aria-label="切换品牌车型">${pickerOptions}</select>`
      : `<span class="trend-model">${esc(first.brand)} · ${esc(displayModel)}</span>`;

    app.insertAdjacentHTML('beforeend', `<div class="model-reports">
      <div class="card model-reports-bar">
        <div class="model-reports-title">
          <strong>${esc(first.brand)} ${esc(displayModel)}</strong>
          ${focusOverride?.label ? '<span class="badge neutral">单代际趋势</span>' : ''}
          ${picker}
          ${gridDraft ? '' : '<button type="button" class="button small trend-reset-btn" data-trend-reset>← 返回全部车型</button>'}
        </div>
        <div class="model-reports-controls">
          <button type="button" class="button small ghost trend-ann-toggle" data-trend-annotations aria-pressed="${showAnnotations}">${showAnnotations ? '隐藏批注' : '显示批注'}</button>
          <div class="trend-grains" role="group" aria-label="时间粒度">${Object.entries(grainNames).map(([k, v]) => `<button type="button" data-grain="${k}">${v}</button>`).join('')}</div>
        </div>
      </div>
      <div class="order-trend-pair">
        <section class="card order-trend" data-trend-kind="orders">
          <header>
            <h2>${esc(displayModel)} ${grainTitles[grain]}留存大定趋势</h2>
            <div class="trend-card-tools">
              <label class="trend-dim-field compact"><span>维度</span><select data-trend-dim="orders" aria-label="留存大定拆分维度" disabled><option value="${isCombinedOrders ? '代际' : '版本'}">${isCombinedOrders ? '代际' : '版本'}</option></select></label>
              <div class="trend-nav"><button type="button" data-move="-1" aria-label="前一屏">‹</button><button type="button" data-move="1" aria-label="后一屏">›</button><button type="button" data-move="latest">最新</button></div>
            </div>
          </header>
          <div class="trend-body"><div class="trend-empty">加载中…</div></div>
        </section>
        <section class="card order-trend" data-trend-kind="locks">
          <header>
            <h2>${esc(displayModel)} ${grainTitles[grain]}交车锁单趋势</h2>
            <div class="trend-card-tools">
              <label class="trend-dim-field compact"><span>维度</span><select data-trend-dim="locks" aria-label="交车锁单拆分维度" disabled><option value="动力">动力</option></select></label>
              <div class="trend-nav"><button type="button" data-move="-1" aria-label="前一屏">‹</button><button type="button" data-move="1" aria-label="后一屏">›</button><button type="button" data-move="latest">最新</button></div>
            </div>
          </header>
          <div class="trend-body"><div class="trend-empty">加载中…</div></div>
        </section>
      </div>
      ${renderStockPanel(ps, focusOverride)}
    </div>`);

    const wrap = app.querySelector('.model-reports');
    if (!wrap) return;
    const orderDimSelect = wrap.querySelector('[data-trend-dim="orders"]');
    const lockDimSelect = wrap.querySelector('[data-trend-dim="locks"]');
    const annBtn = wrap.querySelector('[data-trend-annotations]');
    const modelSelect = wrap.querySelector('[data-trend-model]');
    const resetBtn = wrap.querySelector('[data-trend-reset]');
    if (modelSelect) {
      modelSelect.onchange = () => {
        const [nextBrand, nextModel] = String(modelSelect.value || '').split('\t');
        if (nextBrand && nextModel) applyScopeChoice({ brand: nextBrand, model: nextModel });
      };
    }
    if (resetBtn) resetBtn.onclick = () => applyScopeChoice({ brand: '', model: '' });

    function bindCardInteractions(card) {
      const scroller = card.querySelector('.stacked-chart');
      const nav = card.querySelector('.trend-nav');
      const [back, forward, latest] = card.querySelectorAll('[data-move]');
      if (!scroller) {
        if (nav) nav.hidden = true;
        return;
      }
      const updateNav = () => {
        if (!scroller.isConnected) return;
        const overflow = scroller.scrollWidth > scroller.clientWidth + 1;
        if (nav) nav.hidden = !overflow;
        if (!overflow) return;
        const end = scroller.scrollWidth - scroller.clientWidth - scroller.scrollLeft < 2;
        if (back) back.disabled = scroller.scrollLeft < 2;
        if (forward) forward.disabled = end;
        if (latest) latest.disabled = end;
      };
      scroller.scrollLeft = scroller.scrollWidth;
      scroller.onscroll = updateNav;
      updateNav();
      scroller.onpointerover = e => {
        const hit = e.target.closest?.('.trend-period-hit, .trend-annotation');
        if (hit) showTooltip(hit);
      };
      scroller.onpointerout = e => {
        if (e.target.closest?.('.trend-period-hit, .trend-annotation')) hideTooltip();
      };
      scroller.onfocusin = e => {
        const hit = e.target.closest?.('.trend-period-hit, .trend-annotation');
        if (hit) showTooltip(hit);
      };
      scroller.onfocusout = () => hideTooltip();
    }

    function draw() {
      hideTooltip();
      wrap.querySelectorAll('[data-grain]').forEach(btn => {
        const g = btn.dataset.grain;
        btn.setAttribute('aria-pressed', String(g === grain));
        btn.disabled = !!loaded && !(loaded.orders?.[g] || loaded.locks?.[g]);
      });

      if (annBtn) {
        const hasNotes = !loaded || Boolean(loaded.annotations?.length);
        annBtn.setAttribute('aria-pressed', String(showAnnotations));
        annBtn.textContent = showAnnotations ? '隐藏批注' : '显示批注';
        annBtn.disabled = !hasNotes;
        annBtn.title = !hasNotes ? '当前车型暂无趋势批注' : '';
      }

      function syncDimSelect(selectEl, dims, currentDim, defaultDim) {
        if (!selectEl || !loaded) return currentDim;
        if (dims.length) {
          const chosen = dims.includes(currentDim) ? currentDim : (dims.includes(defaultDim) ? defaultDim : dims[0]);
          selectEl.innerHTML = dims.map(d => opt(d, d, chosen)).join('');
          selectEl.disabled = dims.length <= 1;
          return chosen;
        }
        selectEl.innerHTML = '<option value="">无拆分维度</option>';
        selectEl.disabled = true;
        return '';
      }

      if (loaded) {
        const orderDims = loaded.orders_dimensions?.length ? loaded.orders_dimensions : (loaded.dimensions || []);
        isCombinedOrders = Boolean(loaded.is_combined || (orderDims.includes('代际') && loaded.orders_default_dimension === '代际'));
        const orderDefault = loaded.orders_default_dimension
          || (isCombinedOrders && orderDims.includes('代际') ? '代际' : (orderDims.includes('版本') ? '版本' : (orderDims[0] || '')));
        if (!orderDim) {
          const savedOrder = readBrowserPreference(isCombinedOrders ? orderCombinedDimPref : orderDimPref);
          orderDim = savedOrder && orderDims.includes(savedOrder) ? savedOrder : orderDefault;
        }
        orderDim = syncDimSelect(orderDimSelect, orderDims, orderDim, orderDefault);

        const lockDims = loaded.locks_dimensions?.length ? loaded.locks_dimensions : (loaded.dimensions || []);
        const lockDefault = loaded.locks_default_dimension
          || (lockDims.includes('动力') ? '动力' : (lockDims.includes('版本') ? '版本' : (lockDims[0] || '')));
        if (!lockDim) {
          const savedLock = readBrowserPreference(lockDimPref);
          lockDim = savedLock && lockDims.includes(savedLock) ? savedLock : lockDefault;
        }
        lockDim = syncDimSelect(lockDimSelect, lockDims, lockDim, lockDefault);
      }

      for (const [kind, label, chosenDim, fallbackDim] of [
        ['orders', '留存大定趋势', orderDim, isCombinedOrders ? '代际' : '版本'],
        ['locks', '交车锁单趋势', lockDim, '动力'],
      ]) {
        const card = wrap.querySelector(`[data-trend-kind="${kind}"]`);
        if (!card) continue;
        const heading = card.querySelector('h2');
        const body = card.querySelector('.trend-body');
        if (heading) heading.textContent = `${displayModel} ${grainTitles[grain]}${label}`;
        if (!loaded) {
          body.innerHTML = '<div class="trend-empty">加载中…</div>';
          continue;
        }
        let data = seriesForBlock(loaded[kind]?.[grain], chosenDim, fallbackDim);
        if (kind === 'orders' && data) data = trimLeadingZero(data);
        body.innerHTML = data?.periods?.length
          ? renderStackedTrendSvg(data, `${displayModel} ${grainTitles[grain]}${label}`, {
            grain,
            annotations: loaded.annotations || [],
            showAnnotations,
          })
          : `<div class="trend-empty">暂无${kind === 'orders' ? '留存大定' : '交车锁单'}数据</div>`;
        bindCardInteractions(card);
      }
    }

    if (orderDimSelect) {
      orderDimSelect.onchange = () => {
        orderDim = orderDimSelect.value;
        writeBrowserPreference(isCombinedOrders ? orderCombinedDimPref : orderDimPref, orderDim);
        draw();
      };
    }
    if (lockDimSelect) {
      lockDimSelect.onchange = () => {
        lockDim = lockDimSelect.value;
        writeBrowserPreference(lockDimPref, lockDim);
        draw();
      };
    }

    wrap.onclick = e => {
      const btn = e.target.closest('button');
      if (!btn) return;
      if ('trendAnnotations' in btn.dataset) {
        e.stopPropagation();
        showAnnotations = !showAnnotations;
        writeBrowserPreference(annPref, showAnnotations ? '1' : '0');
        draw();
        return;
      }
      if (btn.dataset.grain && btn.dataset.grain !== grain) {
        e.stopPropagation();
        grain = btn.dataset.grain;
        writeBrowserPreference(grainPref, grain);
        draw();
        return;
      }
      if (btn.dataset.move) {
        e.stopPropagation();
        const card = btn.closest('.order-trend');
        const scroller = card?.querySelector('.stacked-chart');
        if (!scroller) return;
        const move = btn.dataset.move;
        scroller.scrollLeft = move === 'latest'
          ? scroller.scrollWidth
          : scroller.scrollLeft + Number(move) * Math.max(120, Math.floor(scroller.clientWidth * 0.7));
      }
    };

    draw();
    cached.request.then(data => {
      if (!wrap.isConnected) return;
      loaded = data;
      if (!(loaded.orders?.[grain] || loaded.locks?.[grain])) {
        grain = Object.keys(grainNames).find(g => loaded.orders?.[g] || loaded.locks?.[g]) || grain;
      }
      draw();
    }).catch(() => {
      if (wrap.isConnected) {
        loaded = { dimensions: [], orders_dimensions: [], locks_dimensions: [], orders: {}, locks: {}, annotations: [] };
        draw();
      }
    });
  };
})();
