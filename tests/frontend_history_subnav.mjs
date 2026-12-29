import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { dashboardSource as source } from './dashboard_source.mjs';

const html = readFileSync(new URL('../web/index.html', import.meta.url), 'utf8');

// 1. Verify static navigation markup in index.html.
const topNavHtml = html.match(/<nav class="top-nav"[\s\S]*?<\/nav>/)?.[0] || '';
const topButtons = [...topNavHtml.matchAll(/<button[^>]*data-page="([^"]+)"[^>]*aria-label="([^"]+)"[^>]*>/g)]
  .map(([, key, label]) => [key, label]);
assert.deepEqual(topButtons, [
  ['planning', 'SOP计划'],
  ['option-split', '选配拆分'],
  ['reconcile', '资料对账'],
  ['history', '历史分析'],
  ['operation-log', '操作记录'],
]);

const subNavHtml = html.match(/<nav id="sub-nav" class="sub-nav"[^>]*>([\s\S]*?)<\/nav>/)?.[1] || '';
const subButtons = [...subNavHtml.matchAll(/<button[^>]*data-page="([^"]+)"[^>]*aria-label="([^"]+)"[^>]*>/g)]
  .map(([, key, label]) => [key, label]);
assert.deepEqual(subButtons, [
  ['history', '快照与计委'],
  ['matching', '计划匹配率'],
  ['adjustments', '计委调整复盘'],
]);

// 2. Verify runtime highlighting and sub-nav visibility via renderPage() and syncSubNav().
const makeButton = key => {
  const classes = new Set();
  const attrs = new Map();
  return {
    dataset: { page: key },
    classList: {
      toggle(name, force) { force ? classes.add(name) : classes.delete(name); },
      contains(name) { return classes.has(name); },
    },
    setAttribute(name, value) { attrs.set(name, value); },
    getAttribute(name) { return attrs.get(name); },
  };
};

const topNavButtons = topButtons.map(([key]) => makeButton(key));
const subNavButtons = subButtons.map(([key]) => makeButton(key));
const subNavEl = {
  hidden: true,
  querySelectorAll: sel => (sel === '[data-page]' ? subNavButtons : []),
};
const pageTitle = { textContent: '' };

const nodes = new Map([
  ['#page-title', pageTitle],
  ['#sub-nav', subNavEl],
]);

const context = vm.createContext({
  document: {
    querySelector: sel => nodes.get(sel) || null,
    querySelectorAll: (sel, scope) => {
      if (sel === '.top-nav [data-page]') return topNavButtons;
      if (sel === '[data-page]' && scope === subNavEl) return subNavButtons;
      return [];
    },
  },
  localStorage: { getItem: () => null, setItem() {} },
});

vm.runInContext(source.split("document.addEventListener('click'")[0], context);
const run = code => vm.runInContext(code, context);
run(`
  state = null;
  clearPageTools = () => {};
  syncProductScope = () => {};
`);

const checkActive = (buttons, expectedKey) => {
  for (const btn of buttons) {
    const isCurrent = btn.dataset.page === expectedKey;
    assert.equal(btn.classList.contains('active'), isCurrent, `active mismatch for ${btn.dataset.page}`);
    assert.equal(btn.getAttribute('aria-current'), isCurrent ? 'page' : 'false', `aria-current mismatch for ${btn.dataset.page}`);
  }
};

// planning & operation-log hide #sub-nav and highlight themselves
for (const key of ['planning', 'operation-log']) {
  run(`page = '${key}';`);
  assert.equal(run('topNavPage()'), key);
  await run('renderPage()');
  assert.equal(subNavEl.hidden, true);
  checkActive(topNavButtons, key);
}

// history, matching, adjustments all highlight top-nav "history" and show #sub-nav with matching child active
for (const key of ['history', 'matching', 'adjustments']) {
  run(`page = '${key}'; entryEditing = false;`);
  assert.equal(run('topNavPage()'), 'history');
  await run('renderPage()');
  assert.equal(subNavEl.hidden, false);
  checkActive(topNavButtons, 'history');
  checkActive(subNavButtons, key);
}

// entryEditing hides #sub-nav while in matching; exiting restores it
run("page = 'matching'; entryEditing = true; syncSubNav();");
assert.equal(subNavEl.hidden, true);
run('entryEditing = false; syncSubNav();');
assert.equal(subNavEl.hidden, false);
checkActive(subNavButtons, 'matching');

console.log('PASS: history analysis sub-nav groups history, matching, and adjustments with proper highlighting and edit hiding.');
