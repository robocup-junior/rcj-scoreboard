// Execute shipped PickList with a bounded DOM transport double; no browser/layout claim.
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
const list = new Element({'data-group': 'all', 'data-search-label': 'Find a team or school'});
list.parentNode = parent;
const boxes = ['1', '2'].map(value => Object.assign(new Element({name: 'conflict_teams'}), {value, name: 'conflict_teams', checked: value === '2'}));
const rows = ['Gamma (Lindenschule)', 'Beta (Other school)'].map((text, i) => {
  const row = new Element(); row.textContent = text;
  row.nodes = {'input[type="checkbox"], input[type="radio"]': boxes[i], 'label, .form-check-label': row};
  boxes[i].closest = () => row; boxes[i].matches = () => true;
  return row;
});
const groups = ['Soccer Entry', 'Rescue'].map((text, i) => {
  const group = new Element(), title = new Element(); title.textContent = text;
  group.nodes = {':scope > [data-pl-head] .pl-title': title};
  group.contains = row => row === rows[i];
  return group;
});
list.nodes = {'input[type="checkbox"][name], input[type="radio"][name]': boxes[0]};
list.querySelectorAll = k => {
  if (k === '[data-pl-row]') return rows;
  if (k === '[data-pl-group]') return groups;
  if (k.includes('checked')) return boxes.filter(b => b.checked);
  if (k.includes('input')) return boxes;
  return [];
};
const btn = new Element(); btn.hidden = true;
const panel = new Element(), apply = new Element(), pop = new Element({'data-label': 'Teams'});
const form = {submissions: [], requestSubmit() { this.submissions.push(list.picklist.values()); }};
pop.nodes = {'[data-pl-pop-btn]': btn, '[data-pl-pop-panel]': panel, '[data-picklist]': list, '[data-pl-apply]': apply};
pop.closest = k => k === 'form' ? form : k === '[data-pl-popover]' ? pop : null;
pop.contains = el => [btn, panel, list, apply].includes(el);
const document = new Element(); document.readyState = 'complete';
document.querySelectorAll = k => k === '[data-picklist]' ? [list] : k === '[data-pl-popover]' ? [pop] : [];
document.createElement = () => { const el = new Element(); made.push(el); return el; };
document.createTextNode = text => ({textContent: text});
global.document = document; global.window = {};
global.CustomEvent = class { constructor(type, detail) { this.type = type; Object.assign(this, detail); } };
vm.runInThisContext(fs.readFileSync(path.resolve(__dirname, '../../../static/js/picklist.js'), 'utf8'));
window.RCJPickList.init(document); // repeated setup must not duplicate popover handlers
const result = {initialized: {panelHidden: panel.hidden, triggerHidden: btn.hidden}};
btn.emit('click'); result.opened = !panel.hidden;
apply.emit('click'); result.unchangedSubmissions = form.submissions.length;
btn.emit('click');
const search = made.find(el => el.type === 'search');
search.value = 'linden'; search.emit('input');
result.schoolSearch = rows.map(r => r.hidden); result.hiddenSelection = list.picklist.values();
search.value = 'gamma'; search.emit('input'); result.teamSearch = rows.map(r => r.hidden);
search.value = 'rescue'; search.emit('input'); result.leagueSearch = rows.map(r => r.hidden);
search.value = ''; search.emit('input');
boxes[0].checked = true; list.emit('change', {target: boxes[0]});
document.emit('keydown', {key: 'Escape', target: pop}); // the shipped handler is delegated on document
result.changedSubmissions = form.submissions.length; result.postedValues = form.submissions[0];
console.log(JSON.stringify(result));
