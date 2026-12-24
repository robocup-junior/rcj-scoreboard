// Runs the shipped static/js/inspection_form.js without a DOM: the limit check, the result
// prefill and the rules for waiting on photo uploads. Prints the observations as JSON.
const path = require('node:path');
const form = require(path.resolve(__dirname, '../../static/js/inspection_form.js'));

const number = (value, limit) => ({kind: 'number', value, limit});
const bool = answer => ({kind: 'bool', answer});
const out = {};

out.limit = {
  under: form.limitState('1000', 1100, 'g'),
  atLimit: form.limitState('1100', 1100, 'g'),
  over: form.limitState('1100.5', 1100, 'g'),
  comma: form.limitState('1200,5', 1100, 'g'),
  empty: form.limitState('', 1100, 'g'),
  noUnit: form.limitState('', 12.5, ''),
};

out.itemPass = {
  numberUnder: form.itemPass(number('1000', 1100)),
  numberOver: form.itemPass(number('1101', 1100)),
  numberEmpty: form.itemPass(number('', 1100)),
  numberNoLimit: form.itemPass(number('5', null)),
  boolPass: form.itemPass(bool('pass')),
  boolFail: form.itemPass(bool('fail')),
  boolNone: form.itemPass(bool('')),
  choicePass: form.itemPass({kind: 'choice', value: 'ok', passing: ['ok']}),
  choiceFail: form.itemPass({kind: 'choice', value: 'no', passing: ['ok']}),
  choiceNone: form.itemPass({kind: 'choice', value: '', passing: ['ok']}),
  batteryNominal: form.itemPass({kind: 'battery', limit: 12, nominal: '11.1'}),
  batteryCells: form.itemPass({kind: 'battery', limit: 12, cellType: 'lipo', cells: '3'}),
  batteryTooManyCells: form.itemPass({kind: 'battery', limit: 12, cellType: 'lipo', cells: '4'}),
  batteryCellsAtLimit: form.itemPass({kind: 'battery', limit: 11.1, cellType: 'lipo', cells: '3'}),
  batteryMeasuredFull: form.itemPass({kind: 'battery', limit: 11.1, cellType: 'lipo', measured: '12.6'}),
  batteryMeasuredOver: form.itemPass({kind: 'battery', limit: 11.1, cellType: 'lipo', measured: '12.7'}),
  batteryTolerance: form.itemPass({kind: 'battery', limit: 10, tolerance: '5', measured: '10.4'}),
  batteryNothing: form.itemPass({kind: 'battery', limit: 12}),
  batteryNoLimit: [
    {nominal: '7.4'},
    {cellType: 'lipo', cells: '2'},
    {measured: '8.4', tolerance: '5'},
    {cellType: 'lipo', measured: '8.4'},
    {},
  ].map(entered => form.itemPass({kind: 'battery', limit: null, ...entered})),
};

out.suggest = {
  allPass: form.suggestResult([number('900', 1100), bool('pass')]),
  anyFail: form.suggestResult([number('900', 1100), bool('fail'), bool('')]),
  overLimit: form.suggestResult([number('1200', 1100), bool('pass')]),
  unanswered: form.suggestResult([number('900', 1100), bool('')]),
  none: form.suggestResult([]),
};

out.next = {
  prefills: form.nextResult('', false, 'pass'),
  keepsChosen: form.nextResult('conditional', true, 'pass'),
  noSuggestionLeaves: form.nextResult('fail', false, ''),
  followsTheItems: form.nextResult('pass', false, 'fail'),
};

{
  const t = form.createUploadTracker();
  const seen = [t.busy()];
  t.begin(); t.begin();
  seen.push(t.busy());
  t.end();
  seen.push(t.busy()); // one is still running: Save keeps waiting
  t.end();
  seen.push(t.busy());
  t.end(); // a stray end never goes below zero
  seen.push(t.count());
  out.uploads = seen;
}

{
  const c = form.createChangeTracker();
  const seen = [c.dirty()];
  c.photoAdded(); // a photo and nothing else typed
  seen.push(c.dirty());
  c.saved();
  seen.push(c.dirty());
  c.edited();
  seen.push(c.dirty());
  out.changes = seen;
}
console.log(JSON.stringify(out));
