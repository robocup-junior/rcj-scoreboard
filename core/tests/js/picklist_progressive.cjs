// Execute shipped PickList with a bounded DOM transport double; no browser/layout claim. The
// closed field (button, panel, submit) runs in a real browser: tests/browser/test_picklist_field.py.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Element {
  constructor(attrs = {}) { this.attrs = attrs; this.dataset = {}; this.handlers = {}; this.children = []; this.hidden = false; this.value = ''; this.textContent = ''; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  hasAttribute(k) { return k in this.attrs; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, f) { (this.handlers[k] ||= []).push(f); }
  emit(k, more = {}) { (this.handlers[k] || []).forEach(f => f({target: this, preventDefault() {}, ...more})); }
  dispatchEvent(e) { this.emit(e.type, e); }
  appendChild(el) { this.children.push(el); }
  querySelector(k) { return this.nodes?.[k] ?? null; }
  querySelectorAll(k) { return this.lists?.[k] ?? []; }
  closest() { return null; }
  focus() {}
}
const made = [];
const parent = {insertBefore() {}};
const document = new Element(); document.readyState = 'complete';
document.querySelectorAll = () => [];
document.createElement = () => { const el = new Element(); made.push(el); return el; };
document.createTextNode = text => ({textContent: text});
global.document = document; global.window = {addEventListener() {}};
global.CustomEvent = class { constructor(type, detail) { this.type = type; Object.assign(this, detail); } };
global.pgettext = (context, text) => text;
global.gettext = text => text;
global.ngettext = (one, many, count) => (count === 1 ? one : many);
global.interpolate = (format, values) => format.replace(/%\((\w+)\)s/g, (_, name) => values[name]);
vm.runInThisContext(fs.readFileSync(path.resolve(__dirname, '../../../static/js/picklist.js'), 'utf8'));

// A list of five teams in two leagues: it gets a search box.
const list = new Element({'data-group': 'all', 'data-search-label': 'Find a team or school', 'data-select-all': ''});
list.parentNode = parent;
const texts = ['Gamma (Lindenschule)', 'Beta (Other school)', 'Delta (Nordschule)', 'Eta (Südschule)', 'Zeta (Westschule)'];
const boxes = texts.map((_, i) => Object.assign(new Element({name: 'conflict_teams'}), {value: String(i + 1), name: 'conflict_teams', checked: i === 1}));
const rows = texts.map((text, i) => {
  const row = new Element(); row.textContent = text;
  row.nodes = {'input[type="checkbox"], input[type="radio"]': boxes[i]};
  boxes[i].closest = () => row; boxes[i].matches = () => true;
  return row;
});
const groups = ['Soccer Entry', 'Rescue'].map((text, i) => {
  const group = new Element(), title = new Element(); title.textContent = text;
  group.nodes = {':scope > [data-pl-head] .pl-title': title};
  group.contains = row => (rows.indexOf(row) === 0) === (i === 0);
  return group;
});
list.nodes = {'input[type="checkbox"][name], input[type="radio"][name]': boxes[0]};
list.querySelectorAll = k => {
  if (k === '[data-pl-row]') return rows;
  if (k === '[data-pl-group]') return groups;
  if (k.includes('input')) return boxes;
  return [];
};
window.RCJPickList.init({querySelectorAll: k => (k === '[data-picklist]' ? [list] : [])});
const result = {};
const search = made.find(el => el.type === 'search');
search.value = 'linden'; search.emit('input');
result.schoolSearch = rows.map(r => r.hidden); result.hiddenSelection = list.picklist.values();
search.value = 'gamma'; search.emit('input'); result.teamSearch = rows.map(r => r.hidden);
search.value = 'rescue'; search.emit('input'); result.leagueSearch = rows.map(r => r.hidden);
search.value = ''; search.emit('input');
const events = [];
list.addEventListener('picklist:change', e => events.push(e.detail.values));
boxes[0].checked = true; list.emit('change', {target: boxes[0]});
result.ticked = events.slice();

// "Select all": it acts on the rows the search shows, fires one picklist:change, and shows its state.
const all = made.find(el => el.type === 'checkbox');
const tick = (checked) => { all.checked = checked; all.emit('change', {stopPropagation() {}}); };
events.length = 0;
tick(true);
result.selectAll = {values: list.picklist.values(), events: events.length, checked: all.checked};
search.value = 'gamma'; search.emit('input'); // only Gamma shown
tick(false);
result.selectAll.unticksShownOnly = list.picklist.values();
result.selectAll.state = {checked: all.checked, indeterminate: all.indeterminate};
search.value = ''; search.emit('input');
result.selectAll.stateAfter = {checked: all.checked, indeterminate: all.indeterminate};
tick(false); result.selectAll.cleared = list.picklist.values();

// Single mode: a radio list with a "none" row clears to it; without one there is no Clear button.
// Four rows (the "none" row does not count): no search box.
function singleList(withNone, n = 4) {
  const root = new Element({'data-picklist': ''}); root.parentNode = parent;
  const values = [...(withNone ? [''] : []), ...Array.from({length: n}, (_, i) => 'v' + i)];
  const radios = values.map(value => Object.assign(new Element({name: 'f'}), {value, name: 'f', checked: value === 'v0'}));
  const rws = radios.map(r => { const row = new Element(); row.nodes = {'input[type="checkbox"], input[type="radio"]': r}; r.closest = () => row; r.matches = () => true; return row; });
  root.nodes = {'[data-pl-row] input[type="radio"][value=""]': withNone ? radios[0] : null, '[data-pl-row] input[type="radio"]': radios[0], 'input[type="checkbox"][name], input[type="radio"][name]': radios[0]};
  root.querySelectorAll = k => k === '[data-pl-row]' ? rws : k.includes('input') ? radios : [];
  const from = made.length;
  window.RCJPickList.init({querySelectorAll: k => (k === '[data-picklist]' ? [root] : [])});
  const mine = made.slice(from);
  return {root, radios, search: mine.some(el => el.type === 'search'), clear: mine.find(el => /pl-clear/.test(el.className || '')), count: mine.find(el => el.className === 'pl-count')};
}
const none = singleList(true);
const before = none.root.picklist.values();
none.root.picklist.clear();
const afterApi = {noneChecked: none.radios[0].checked, values: none.root.picklist.values(), count: none.count.textContent};
none.radios[2].checked = true; none.radios[0].checked = false;
none.clear.emit('click');
const afterClick = {noneChecked: none.radios[0].checked, values: none.root.picklist.values(), count: none.count.textContent};
result.single = {before, afterApi, afterClick, noNoneHasClear: !!singleList(false).clear};
result.search = {fourRowsAndNone: none.search, fiveRows: singleList(false, 5).search};
console.log(JSON.stringify(result));
