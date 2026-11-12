// Execute the real publish controller with a small DOM around its non-modal popup.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.env.CALENDAR_SOURCE || 'static/js/calendar_app.js', 'utf8');
const start = source.indexOf('  (function wirePublish() {');
const end = source.indexOf('\n  })();', start) + '\n  })();'.length;
assert(start >= 0 && end > start);
function element() { return {hidden: false, textContent: '', dataset: {}, classList: {add() {}}, addEventListener(k, f) {this[k] = f}, replaceChildren() {}, focus() {}, append() {}}; }
const box = element(), root = element(), verb = element(), go = element(), dialog = element();
verb.value = 'publish'; verb.selectedIndex = 0; verb.options = [{text: 'Publish'}];
dialog.show = () => {}; dialog.close = () => {};
const a = {key:'event:1', kind:'event', id:1, item:{edit:true, publishable:true, token:'old-a', pub:'draft', name:'A'}};
const b = {key:'event:2', kind:'event', id:2, item:{edit:true, publishable:true, token:'old-b', pub:'draft', name:'B'}};
let selected = [a], posted;
const notice = element(); notice.dataset.pubNotice = 'batch';
const nodes = Object.fromEntries(['data-pub-title','data-pub-warning','data-pub-urgent','data-pub-others','data-pub-note','data-pub-slice','data-pub-cancel','data-pub-notice="batch"'].map(k => ['['+k+']', element()]));
function $(selector, scope) { if (selector === '[data-calendar-publish]') return box; if (selector === 'select') return verb; if (selector === 'button') return go; if (selector === '#cal2-publish') return dialog; return nodes[selector]; }
const ctx = { $, $$: () => [notice], root, selection: () => selected, D: {urls:{publishPreview:'/preview',publish:'/publish'}},
  fetch: async () => ({status:200,json:async () => ({ok:true, items:[{id:1, kind:'event', code:'A', what:'is new'}]})}),
  h: () => element(), toast() {}, post: async (url, body) => {posted = body; return {status:200,json:{ok:true}}},
  reload: async () => {}, location:{search:''}, URLSearchParams, window:{}, S:{sel:new Set()}, refreshSel() {}, MATCH:{}, TBL:{} };
vm.runInNewContext(source.slice(start, end), ctx);
(async () => {
  go.click();
  await new Promise(setImmediate); await new Promise(setImmediate);
  selected = [b]; verb.value = 'unpublish';
  notice.onclick();
  await new Promise(setImmediate);
  assert.equal(posted.verb, 'publish');
  assert.deepEqual(JSON.parse(JSON.stringify(posted.items)), [{kind:'event',id:1}]);
  assert.equal(posted.tokens['event:1'], 'old-a');
  // A cancelled item remains non-editable for dragging, but a publish deep link opens its preview.
  const cancelled = {key:'event:3', kind:'event', id:3, item:{edit:false, publishable:true, token:'c', pub:'changed', name:'Cancelled'}};
  const chosen = new Set(); let previewed = '';
  const deep = {...ctx, location:{search:'?publish=event:3'}, S:{sel:chosen},
    selection: () => chosen.has(cancelled.key) ? [cancelled] : [],
    fetch: async (url) => {previewed = url; return {status:200, json:async () => ({ok:true,items:[{id:3,kind:'event',code:'Cancelled',what:'changed'}]})}}};
  vm.runInNewContext(source.slice(start, end), deep);
  await new Promise(setImmediate); await new Promise(setImmediate);
  assert.match(previewed, /event:3/);
})().catch(e => {console.error(e); process.exitCode = 1});
