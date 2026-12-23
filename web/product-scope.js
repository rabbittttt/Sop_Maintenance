/* The scope survives navigation. Free text is a page-local filter; a model choice
   carries its brand and year. */
let optionSearch = '';
let scopeRefreshTimer;
let productScopeControl;

function scopeText(value) {
  return value.trim().toLowerCase().replace(/[\s·]+/g, ' ');
}

function scopeSearch(term) {
  const words = scopeText(term).split(' ').filter(Boolean);
  return (...parts) => {
    const text = scopeText(parts.filter(Boolean).join(' '));
    return words.every(word => text.includes(word));
  };
}

function scopeChoices(available, term) {
  const options = [], seen = new Set();
  const matches = scopeSearch(term);
  for (const product of available) {
    if (brand && product.brand !== brand) continue;
    const key = modelGroupKey(product);
    const label = (brand ? '' : product.brand + ' · ') + product.model;
    if (!seen.has(key)) {
      seen.add(key);
      if (matches(product.brand, product.model))
        options.push({label, brand:product.brand, model:product.model});
    }
    if (page !== 'planning' || isModelPlan(product)) continue;
    const versionLabel = label + ' · ' + product.version;
    if (matches(product.brand, product.model, product.version))
      options.push({label:versionLabel, brand:product.brand, model:product.model, version:product.version, id:product.id});
  }
  return term.trim() ? options : [{label:'全部车型',brand,model:''}, ...options];
}

function scopeValue() {
  if (page === 'planning' && query) return model ? model + ' · ' + query : query;
  if (page === 'option-split' && optionSearch) return optionSearch;
  return model;
}

function applyScopeChoice(choice) {
  clearTimeout(scopeRefreshTimer);
  if (page === 'planning') document.scrollingElement?.scrollTo(0, 0);
  brand = choice.brand;
  model = choice.model;
  query = page === 'planning' ? choice.version || '' : '';
  optionSearch = '';
  selected = null;
  return renderPage();
}

function mountProductScope(host) {
  host.innerHTML = `<label class="field inline-field"><span>品牌</span><select id="brand-filter"></select></label>
    <div class="field inline-field scope-model-field"><label for="scope-model-search">车型</label>
      <div class="scope-model-input"><input type="text" id="scope-model-search" role="combobox" autocomplete="off" aria-autocomplete="list" aria-expanded="false" aria-controls="scope-model-list">
        <button type="button" class="scope-clear" aria-label="清空车型筛选" title="清空">×</button>
        <button type="button" class="scope-open" aria-label="选择车型" title="选择车型">▾</button>
      </div><div class="scope-model-list" id="scope-model-list" role="listbox" aria-label="车型候选" hidden></div>
    </div>`;
  const input = host.querySelector('#scope-model-search'), list = host.querySelector('#scope-model-list');
  const brandSelect = host.querySelector('#brand-filter'), clear = host.querySelector('.scope-clear'), open = host.querySelector('.scope-open');
  let choices = [], index = -1, catalog = [], editing = false, brandMarkup = '', suggestionKey = '';
  const syncActiveState = () => {
    brandSelect.classList.toggle('is-active', Boolean(brandSelect.value));
    input.closest('.scope-model-input')?.classList.toggle('is-active', Boolean(input.value));
  };
  const close = () => {
    editing = false;
    suggestionKey = '';
    list.hidden = true;
    input.setAttribute('aria-expanded','false');
    input.removeAttribute('aria-activedescendant');
    input.value = scopeValue();
    clear.hidden = !input.value;
    syncActiveState();
  };
  const suggest = term => {
    const next = scopeChoices(catalog,term);
    const key = JSON.stringify(next);
    if (!list.hidden && key === suggestionKey) return;
    suggestionKey = key;
    choices = next;
    index = -1;
    input.removeAttribute('aria-activedescendant');
    list.innerHTML = choices.map((choice,i) => `<div role="option" aria-selected="false" id="scope-choice-${i}" data-index="${i}">${esc(choice.label)}</div>`).join('') || '<div class="scope-empty" role="presentation">无匹配项</div>';
    list.hidden = false;
    input.setAttribute('aria-expanded','true');
  };
  const choose = choice => {
    input.focus();
    close();
    applyScopeChoice(choice).catch(err=>toast(err.message,true));
  };
  const activate = next => {
    if (!choices.length) return;
    if (index >= 0) list.children[index]?.setAttribute('aria-selected','false');
    index = next;
    const current = list.children[index];
    current.setAttribute('aria-selected','true');
    input.setAttribute('aria-activedescendant',current.id);
    current.scrollIntoView({block:'nearest'});
  };
  let previous;
  input.onfocus = () => {
    previous = {model, query, optionSearch, selected};
    input.select();
    suggest('');
  };
  input.onclick = () => { if (list.hidden) suggest(''); };
  input.onblur = close;
  input.oninput = event => {
    if (event?.isComposing) return;
    editing = true;
    const value = input.value;
    suggest(value);
    clear.hidden = !value;
    syncActiveState();
    if (page === 'matching') return;
    model = ''; selected = null;
    if (page === 'option-split') { optionSearch = value; query = ''; }
    else { query = value; optionSearch = ''; }
    clearTimeout(scopeRefreshTimer);
    const targetPage = page;
    scopeRefreshTimer = setTimeout(() => {
      if (page !== targetPage || gridDraft) return;
      if (page === 'planning') {
        document.scrollingElement?.scrollTo(0, 0);
        planning();
      } else if (optionMix) optionPageRender();
    },150);
  };
  input.onkeydown = e => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (list.hidden) suggest('');
      activate(e.key === 'ArrowDown' ? Math.min(choices.length-1,index+1) : (index<=0 ? choices.length-1 : index-1));
    } else if (e.key === 'Enter' && !list.hidden) {
      e.preventDefault();
      const text = scopeText(input.value);
      const exact = choices.filter(c => c.model && [
        [c.brand, c.model, c.version], [c.model, c.version]
      ].some(parts => scopeText(parts.filter(Boolean).join(' ')) === text));
      const choice = index >= 0 ? choices[index] : exact.length === 1 ? exact[0] : choices.length === 1 ? choices[0] : null;
      if (choice) choose(choice); else if (page !== 'matching') close();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      clearTimeout(scopeRefreshTimer);
      const restore = editing && previous && page !== 'matching';
      if (restore) ({model, query, optionSearch, selected} = previous);
      close();
      if (restore && !gridDraft) {
        if (page === 'planning') planning();
        else if (optionMix) optionPageRender();
      }
    }
  };
  list.onmousedown = e => e.preventDefault();
  list.onclick = e => {
    const option = e.target.closest('[data-index]');
    if (option) choose(choices[Number(option.dataset.index)]);
  };
  open.onmousedown = clear.onmousedown = e => e.preventDefault();
  open.onclick = () => { const wasOpen=!list.hidden; input.focus(); if (wasOpen) close(); else suggest(''); };
  clear.onclick = () => choose({brand,model:''});
  return { close, update(available) {
    catalog = available;
    const brands = visibleBrands();
    const html = [opt('','全部品牌',brand), ...brands.map(b=>opt(b,b,brand))].join('');
    if (brandMarkup !== html) { brandSelect.innerHTML = html; brandMarkup = html; }
    brandSelect.value = brand;
    input.placeholder = '全部车型';
    input.title = page === 'option-split' ? '全部车型 · 可输入车型或年款' : '全部车型 · 可输入车型或版本';
    const disabled = Boolean(gridDraft || generationSwitchPending || generationViewError);
    for (const control of [brandSelect,input,open,clear]) control.disabled = disabled;
    if (disabled) close();
    if (!editing) input.value = scopeValue();
    clear.hidden = !input.value;
    syncActiveState();
    if (!list.hidden) suggest(editing ? input.value : '');
  }};
}

function syncProductScope() {
  const host = $('#scope-filters');
  if (!host) return;
  host.hidden = !state || !['planning','option-split','matching'].includes(page);
  if (host.hidden) { productScopeControl?.close(); return; }
  productScopeControl ||= mountProductScope(host);
  productScopeControl.update(products({applyFilters:false}));
}
