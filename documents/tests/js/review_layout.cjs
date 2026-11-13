// Runs the pure helpers of static/js/review_layout.js (section matching and the divider limits)
// without a DOM and prints the results as JSON for documents/tests/test_review_layout_js.py.
const path = require('node:path');
const {normalizeTitle, findSection, clampDivider} =
  require(path.resolve(__dirname, '../../../static/js/review_layout.js'));

const blocks = [{id: 'b1', title: 'Robot Design'}, {id: 'b2', title: '2. robot  design!'}, {id: 'b3', title: ''}];

console.log(JSON.stringify({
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
