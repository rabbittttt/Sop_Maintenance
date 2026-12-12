const operationLogEntities = [
  ['', '全部操作'], ['plan', 'SOP计划'], ['demand', '要货计划'],
  ['receipt', '实际入库量'], ['catalog', '车型与版本'], ['committee', '计委决策'], ['reconcile', '资料对账']
];
let operationLogCursors = [''];
let operationLogRequest = 0;
let operationLogLoading = false;
let operationLogMarkup = '';

function pollOperationLog() {
  if (page === 'operation-log' && !document.hidden && !operationLogLoading &&
      operationLogCursors.length === 1 && $('#operation-log-results')) {
    return operationLogPage({background:true});
  }
}

function applyOperationLogSearch(term) {
  const query = String(term || '').trim().toLowerCase();
  const rows = typeof document?.querySelectorAll === 'function'
    ? [...document.querySelectorAll('#operation-log-results tbody tr')] : [];
  for (const row of rows) {
    row.hidden = Boolean(query) && !row.textContent.toLowerCase().includes(query);
  }
}

function operationLogRow(item) {
  const changes = item.changes?.length ? item.changes : [item];
  const values = key => [...new Set(changes.map(change => change[key] || ''))];
  const subjects = values('subject'), months = values('month'), actions = values('action');
  const reasons = values('reason');
  const subject = subjects.length === 1 ? subjects[0] : `${subjects.length} 个对象`;
  const month = months.length === 1 ? months[0] : '';
  const reason = reasons.length === 1 ? reasons[0] : '';
  const details = changes.map(change => {
    const context = [actions.length > 1 && change.action, subjects.length > 1 && change.subject,
      months.length > 1 && change.month].filter(Boolean).join(' · ');
    const note = reasons.length > 1 && change.reason;
    return `<li>${context ? `<strong>${esc(context)}</strong> ` : ''}${esc(change.detail || '—')}${note ? ` <span class="muted">（${esc(note)}）</span>` : ''}</li>`;
  });
  const visibleDetails = details.length > 6
    ? `<ul class="operation-changes">${details.slice(0, 6).join('')}</ul><details class="operation-changes-more"><summary>展开其余 ${details.length - 6} 项变更（共 ${details.length} 项）</summary><ul class="operation-changes">${details.slice(6).join('')}</ul></details>`
    : `<ul class="operation-changes">${details.join('')}</ul>`;
  return `<tr>
    <td>${esc(dateText(item.recorded_at))}</td>
    <td>${esc(item.owner || '—')}</td>
    <td>${esc(actions.length === 1 ? actions[0] : '批量维护')}</td>
    <td>${esc(subject || '—')}${month ? `<small>${esc(month)}</small>` : ''}</td>
    <td>${visibleDetails}${reason ? `<small>${esc(reason)}</small>` : ''}</td>
  </tr>`;
}

function operationLogTable(items) {
  if (!items.length) return '<div class="empty-state">暂无操作记录</div>';
  const rows = items.map(operationLogRow).join('');
  return `<div class="table-scroll" tabindex="0" aria-label="操作记录"><table class="detail-table operation-log-table" aria-label="操作记录">
    <thead><tr>${['操作时间','维护账号','操作','对象 / 月份','变更内容'].map(col => `<th scope="col">${col}</th>`).join('')}</tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

async function operationLogPage({background=false}={}) {
  if (page !== 'operation-log') return;
  let filter = $('#operation-log-filter');
  if (!filter) {
    operationLogCursors = [''];
    $('#page-tools').innerHTML = `<span id="operation-log-page-count" class="muted"></span>
      <label class="field inline-field">业务类型
      <select id="operation-log-filter">${operationLogEntities.map(([id, label]) => opt(id, label, '')).join('')}</select>
      </label><label class="field inline-field">筛选<input id="operation-log-search" type="search" placeholder="账号、车型或变更内容"></label>`;
    $('#app').innerHTML = pageHeading() + '<section class="card operation-log-card" aria-label="操作记录"><div id="operation-log-results"></div></section>';
    filter = $('#operation-log-filter');
    filter.onchange = () => {
      operationLogCursors = [''];
      return operationLogPage();
    };
    const search = $('#operation-log-search');
    if (search) {
      search.oninput = () => applyOperationLogSearch(search.value);
    }
  }
  const request = ++operationLogRequest;
  operationLogLoading = true;
  const content = $('#operation-log-results');
  const isCurrent = () => request === operationLogRequest && page === 'operation-log' && content.isConnected;
  const params = new URLSearchParams();
  if (filter.value) params.set('entity', filter.value);
  const cursor = operationLogCursors.at(-1);
  if (cursor) params.set('cursor', cursor);
  if (!background) {
    operationLogMarkup = '';
    $('#operation-log-page-count').textContent = '';
    content.setAttribute('aria-busy', 'true');
    content.innerHTML = '<div class="loading-state compact" role="status"><span class="loading-spinner" aria-hidden="true"></span><span>正在读取操作记录…</span></div>';
  }
  try {
    const {items, next_cursor: next, remaining_pages: remainingPages} = await api('/api/operations' + (params.size ? '?' + params : ''));
    if (!isCurrent()) return;
    const pageNumber = operationLogCursors.length;
    const totalPages = pageNumber - 1 + remainingPages;
    const pageLabel = totalPages ? `第 ${pageNumber} 页 / 共 ${totalPages} 页` : '共 0 页';
    const pageCount = $('#operation-log-page-count');
    if (pageCount.textContent !== pageLabel) pageCount.textContent = pageLabel;
    const pager = pageNumber > 1 || next ? `<div class="table-footer">
      <span>${pageLabel}</span><div class="toolbar">
        <button type="button" class="button small" id="operation-log-prev"${pageNumber === 1 ? ' disabled' : ''}>上一页</button>
        <button type="button" class="button small" id="operation-log-next"${next ? '' : ' disabled'}>下一页</button>
      </div></div>` : '';
    const markup = operationLogTable(items) + pager;
    if (background && markup === operationLogMarkup && (next || '') === content.dataset.nextCursor) return;
    operationLogMarkup = markup;
    content.dataset.nextCursor = next || '';
    content.innerHTML = markup;
    applyOperationLogSearch($('#operation-log-search')?.value || '');
    if (pager) {
      $('#operation-log-prev').onclick = () => { operationLogCursors.pop(); return operationLogPage(); };
      $('#operation-log-next').onclick = () => { operationLogCursors.push(next); return operationLogPage(); };
    }
  } catch (error) {
    if (!isCurrent() || background) return;
    content.innerHTML = `<div class="empty-state"><span role="alert">${esc(error.message || '操作记录读取失败')}</span>
      <button type="button" class="button small" id="operation-log-retry">重试</button></div>`;
    $('#operation-log-retry').onclick = operationLogPage;
  } finally {
    if (request === operationLogRequest) operationLogLoading = false;
    if (!background && isCurrent()) content.setAttribute('aria-busy', 'false');
  }
}
