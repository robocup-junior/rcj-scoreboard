// Execute the shipped scripts with a small DOM transport double. This does not test layout.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const cfg = JSON.parse(process.argv[2]);
const result = {requests: [], moves: [], assigned: [], dialogs: 0};
class Element {
  constructor(attrs = {}) { this.attrs = attrs; this.handlers = {}; this.children = []; this.dataset = {}; this.value = ''; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  hasAttribute(k) { return k in this.attrs; }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(k, f) { (this.handlers[k] ||= []).push(f); }
  emit(k, more = {}) { const e = {target: this, ...more}; (this.handlers[k] || []).forEach(f => f(e)); }
  querySelector(k) { return (this.nodes || {})[k] || null; }
  querySelectorAll(k) { return (this.lists || {})[k] || []; }
  appendChild(el) { this.children.push(el); }
  set innerHTML(v) { this.children = []; }
  closest() { return null; }
}
const save = new Element(), stay = new Element(), action = new Element(), next = new Element();
action.value = cfg.action || 'finish'; next.value = '/t/old/edit/';
const move = new Element(cfg.moveAttrs || {'data-wizard-guard': '', action: '/t/old/setup/move/'});
move.action = move.attrs.action;
move.nodes = {'input[name="action"]': action, 'input[name="next"]': cfg.close ? next : null};
move.submit = () => result.moves.push({url: move.action, next: next.value, action: action.value});
const dialog = new Element();
dialog.nodes = {'[data-wizard-save]': save, '[data-wizard-stay]': stay};
dialog.showModal = () => { result.dialogs++; }; dialog.close = () => {};
const bar = new Element(); bar.style = {setProperty() {}};
bar.nodes = {'[data-wizard-dialog]': dialog}; bar.contains = el => el === move;
const form = new Element({method: 'post', action: cfg.formAction || '/t/old/edit/'});
form.elements = [{name: 'name', type: 'text'}];
form.fields = cfg.confirmation ? Object.entries(cfg.formValues || {}) : [['name', 'Before']];
const category = new Element(); category.nodes = {'input[type="radio"]:checked': {value: cfg.category || 'match'}};
const box = new Element(); box.value = cfg.level || 'everyone'; box.checked = true;
box.matches = () => true;
const tree = new Element(); tree.lists = {'input[name="level"]:checked': [box]};
const list = new Element(), times = new Element();
function reminderRow() {
  const li = new Element(), number = new Element(), unit = new Element();
  li.nodes = {'input[type="number"]': number, select: unit}; return li;
}
const rows = new Element();
rows.nodes = {'[data-reminder-list]': list, '[data-reminder-template]': {content: {cloneNode: reminderRow}}};
rows.querySelectorAll = () => list.children;
const at = new Element(); at.nodes = {'[data-once-list]': times};
at.querySelectorAll = () => times.children.map(li => li.nodes.input);
const summary = new Element(); summary.nodes = {ul: new Element()};
const root = new Element(cfg.unsaved ? {'data-wizard-unsaved': ''} : {});
root.dataset.api = '/t/old/setup/reminders/';
root.nodes = {'[data-rem-category]': category, '[data-rem-tree]': tree, '[data-reminder-rows]': rows,
  '[data-reminder-at-rows]': at, '[data-rem-summary]': summary};
for (const k of ['line', 'now', 'error', 'toast']) root.nodes[`[data-rem-${k}]`] = new Element();
const explicitSave = new Element(); explicitSave.dataset.remDo = 'replace';
root.lists = {'[data-rem-do]': [explicitSave]};
global.document = {
  readyState: 'complete', querySelector: k => k === '[data-wizard-bar]' ? bar : k === '[data-reminder-step]' ? root : null,
  querySelectorAll: k => k === 'form' ? [form] : k === '[data-wizard-editor]' ? [root] : [],
  addEventListener() {}, createElement: () => new Element(), open() {}, write(html) { result.html = html; }, close() {},
};
global.window = {RCJReminderRows: {append: () => { const li = reminderRow(); list.children.push(li); return li; }, unit: () => 'minutes'},
  addEventListener() {}, location: {href: '/t/old/edit/', assign: u => result.assigned.push(u)}, confirm: () => true};
global.FormData = class extends Array { constructor(f) { super(...f.fields); } };
global.setTimeout = (fn, ms) => { if (!ms) fn(); return 1; };
global.clearTimeout = () => {};
global.fetch = async (url, opts = {}) => {
  result.requests.push({url, method: opts.method || 'GET', body: typeof opts.body === 'string' ? JSON.parse(opts.body) : null,
    fields: opts.body instanceof FormData ? Array.from(opts.body) : null});
  if (opts.headers?.['X-Requested-With'] === 'wizard') {
    if (cfg.confirmation) return {status: 200, headers: {get: () => null}, text: async () => cfg.confirmationHtml};
    const headers = cfg.refused ? {'X-Wizard-Saved': '0', 'X-Wizard-Location': '/login/'} :
      {'X-Wizard-Saved': '1', 'X-Wizard-Move': '/t/new/setup/move/', 'X-Wizard-Location': '/t/new/edit/'};
    return {headers: {get: k => headers[k] || null}, text: async () => 'invalid form'};
  }
  const failed = cfg.fail && opts.method === 'POST';
  return {status: failed ? 400 : 200, json: async () => failed ? {error: 'Refused'} :
    {line: 'this place', now: '15 minutes', rows: [15], at: [], bullets: [], message: 'Saved'}};
};
const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
function load(name) { vm.runInThisContext(fs.readFileSync(path.join(process.cwd(), 'static/js', name), 'utf8')); }
(async () => {
  window.fetch = fetch; load('rcj.js'); global.rcj = window.rcj;
  load('reminder_step.js'); await flush();
  if (cfg.level) { tree.emit('change', {target: box}); await flush(); }
  load('wizard.js');
  if (cfg.formDirty) form.fields = cfg.confirmation ? [...form.fields, ['enabled', 'on']] : [['name', 'After']];
  if (cfg.reminderDirty) { list.children[0].nodes['input[type="number"]'].value = '23'; root.emit('input'); }
  if (cfg.explicit) { explicitSave.emit('click'); await flush(); }
  let prevented = false;
  bar.emit('submit', {target: move, preventDefault() { prevented = true; }});
  if (!prevented) move.submit();
  else { (cfg.stay ? stay : save).emit('click'); await flush(); }
  result.error = root.nodes['[data-rem-error]'].textContent;
  console.log(JSON.stringify(result));
})().catch(e => { console.error(e); process.exitCode = 1; });
