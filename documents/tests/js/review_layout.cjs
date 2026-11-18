// Runs the pure helpers of static/js/review_layout.js (section matching and the divider limits)
// without a DOM and prints the results as JSON for documents/tests/test_review_layout_js.py.
const path = require('node:path');
// The divider is wired against fakes: a store, a window and two elements.
const store = {};
globalThis.localStorage = {getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = v; }};
globalThis.matchMedia = () => ({matches: true});
globalThis.addEventListener = () => {};
require(path.resolve(__dirname, '../../../static/js/rcj.js'));
const {normalizeTitle, findSection, clampDivider, wireDivider} =
  require(path.resolve(__dirname, '../../../static/js/review_layout.js'));

const blocks = [{id: 'b1', title: 'Robot Design'}, {id: 'b2', title: '2. robot  design!'}, {id: 'b3', title: ''}];

function divider(total) {
  const attrs = {}; const handlers = {}; const vars = {};
  const el = {
    offsetWidth: 8,
    setAttribute: (k, v) => { attrs[k] = v; },
    getAttribute: k => attrs[k],
    addEventListener: (type, fn) => { handlers[type] = fn; },
    hasPointerCapture: () => false,
  };
  const panes = {clientWidth: total + 8, style: {setProperty: (k, v) => { vars[k] = v; }}, classList: {add() {}, remove() {}}};
  wireDivider(panes, el);
  const press = key => handlers.keydown({key, preventDefault() {}});
  return {attrs, vars, press};
}
const fresh = divider(1000);
const freshState = {...fresh.attrs, var: fresh.vars['--doc-w']};
fresh.press('Home'); const home = fresh.attrs['aria-valuenow'];
fresh.press('End'); const end = fresh.attrs['aria-valuenow'];
fresh.press('ArrowLeft'); const left = fresh.attrs['aria-valuenow'];
const saved = store['review:divider'];
const narrow = divider(400);
const remembered = divider(1000);

console.log(JSON.stringify({
  fresh: freshState, home, end, left, saved,
  narrowDivider: narrow.attrs, remembered: {now: remembered.attrs['aria-valuenow']},
  numbered: normalizeTitle('2. Robot Design!'),
  spaced: normalizeTitle('  ROBOT   design '),
  dotted: normalizeTitle('3.1 Testing'),
  bareDot: normalizeTitle('2.Testing'),
  roman: normalizeTitle('iv) Software'),
  word: normalizeTitle('Civil engineering'),
  empty: normalizeTitle(''),
  onlyNumber: normalizeTitle('2.'),
  matched: findSection('1) Robot design', blocks),
  firstWins: findSection('robot design', [blocks[1], blocks[0]]),
  none: findSection('Software', blocks),
  emptyTitle: findSection('', blocks),
  emptyAfterNormalising: findSection('3.', blocks),
  noBlocks: findSection('Robot design', []),
  low: clampDivider(10, 1000),
  high: clampDivider(990, 1000),
  inside: clampDivider(500, 1000),
  custom: clampDivider(10, 1000, 100),
  narrow: clampDivider(100, 500),
}));
