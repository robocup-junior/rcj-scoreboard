// Runs the shipped static/js/review_form.js (buildSend, statusText) with PortalForm.createAutosave
// against a fake fetch: retries with backoff, network errors, auth, 409 and independent items.
const path = require('node:path');
globalThis.document = {querySelector: () => ({getAttribute: () => 'tok'})};
require(path.resolve(__dirname, '../../../static/js/rcj.js'));
const {createAutosave} = require(path.resolve(__dirname, '../../../static/js/autosave.js'));
const {buildSend, statusText, rangeFor, keyToScore, createHold, submitDialog, showRangesDefault} = require(path.resolve(__dirname, '../../../static/js/review_form.js'));

function make(replies) {
  const calls = [];
  const timers = [];
  const states = [];
  const refused = [];
  globalThis.fetch = (url, init) => {
    calls.push({url, body: JSON.parse(init.body), csrf: init.headers['X-CSRFToken']});
    const r = replies.shift();
    if (r && r.redirected) return Promise.resolve({status: 200, redirected: true, json: () => Promise.reject(new Error('html'))});
    if (r === 'network') return Promise.reject(new TypeError('offline'));
    const type = r.html ? 'text/html' : 'application/json';
    return Promise.resolve({status: r.status, headers: {get: () => type}, json: () => r.html ? Promise.reject(new Error('html')) : Promise.resolve(r.data || {})});
  };
  const saver = createAutosave({
    send: buildSend({url: '/save/'}),
    getDelay: () => 1,
    setTimer: (fn, ms) => { timers.push({fn, ms}); return timers.length - 1; },
    clearTimer: id => { if (timers[id]) timers[id].fn = null; },
    on: {state: s => states.push(statusText(s)), refused: m => refused.push(m)},
  });
  return {calls, timers, states, refused, saver};
}
const ok = {status: 200, data: {saved: true, scored: 1, total: 2}};
const tick = () => new Promise(r => setTimeout(r, 0));

(async () => {
  const out = {};

  // (a) 500 then 200: retried after the delay, the wait doubling, status failed then saved.
  let t = make([{status: 500}, {status: 500}, ok]);
  t.saver.init('q:7', null, '');
  await t.saver.change('q:7', 4, true);
  out.firstBody = t.calls[0].body;
  out.csrf = t.calls[0].csrf;
  out.wait1 = t.timers[t.timers.length - 1].ms;
  out.afterFirst = t.states[t.states.length - 1];
  t.timers[t.timers.length - 1].fn();
  await tick();
  out.wait2 = t.timers[t.timers.length - 1].ms;
  t.timers[t.timers.length - 1].fn();
  await tick();
  out.calls500 = t.calls.length;
  out.afterRecover = t.states[t.states.length - 1];
  out.retriedValue = t.calls[2].body.value;

  // (b) a network error keeps the value and retries.
  t = make(['network', ok]);
  t.saver.init('c:overall', '', '');
  await t.saver.change('c:overall', 'good work', true);
  out.networkState = t.states[t.states.length - 1];
  t.timers[t.timers.length - 1].fn();
  await tick();
  out.networkBody = t.calls[1].body;
  out.networkRecovered = t.states[t.states.length - 1];

  // (c) 401 -> auth, retried.
  t = make([{status: 401}, {status: 401}]);
  t.saver.init('q:1', null, '');
  await t.saver.change('q:1', 2, true);
  t.timers[t.timers.length - 1].fn();
  await tick();
  out.auth401 = t.states[t.states.length - 1];

  // (d) 409 -> refused with the server's message, nothing more is sent.
  t = make([{status: 409, data: {error: 'This review was submitted. Ask an organizer to reopen it.'}}, ok]);
  t.saver.init('q:1', null, '');
  await t.saver.change('q:1', 2, true);
  await t.saver.change('q:1', 3, true);
  out.refused = t.refused;
  out.sentAfterRefusal = t.calls.length;

  // 403 and 423 are final: no retry, the reason is shown. A redirect to sign-in is auth.
  for (const [code, name] of [[403, 'forbidden'], [423, 'archived']]) {
    t = make([{status: code, data: {error: 'x'}}, ok]);
    t.saver.init('q:1', null, '');
    await t.saver.change('q:1', 2, true);
    out[name] = {refused: t.refused, timers: t.timers.length, calls: t.calls.length};
  }
  // A CSRF failure is an HTML 403: not "no longer assigned"; it is retried as an auth failure.
  t = make([{status: 403, html: true}, ok]);
  t.saver.init('q:1', null, '');
  await t.saver.change('q:1', 2, true);
  out.csrf403 = {refused: t.refused, state: t.states[t.states.length - 1], timers: t.timers.length};
  t = make([{redirected: true}]);
  t.saver.init('q:1', null, '');
  await t.saver.change('q:1', 2, true);
  out.redirect = t.states[t.states.length - 1];

  // 400: the answer is refused and not sent again until it changes.
  t = make([{status: 400, data: {error: 'Score must be between 1 and 6.'}}, ok]);
  t.saver.init('q:1', null, '');
  await t.saver.change('q:1', 9, true);
  await t.saver.flush('q:1');
  out.rejectedCalls = t.calls.length;
  out.rejectedState = t.states[t.states.length - 1];

  // (e) two items save independently; empty score is sent as null.
  t = make([ok, ok]);
  t.saver.init('q:1', 3, '');
  t.saver.init('c:12', '', '');
  await Promise.all([t.saver.change('q:1', null, true), t.saver.change('c:12', 'note', true)]);
  out.independent = t.calls.map(c => c.body);

  // (f) the version the page shows goes along with each save, so the server can refuse a stale first save.
  const seen = [];
  globalThis.fetch = (url, init) => { seen.push(JSON.parse(init.body)); return Promise.resolve({status: 200, json: () => Promise.resolve({})}); };
  const versioned = buildSend({url: '/save/', version: () => '12'});
  await versioned('q:5', 3);
  out.versioned = seen[0];

  // Scoring aids (pure functions).
  const levels = [{first: 1, last: 2, description: 'weak'}, {first: 3, last: 4, description: 'ok'}];
  out.range = {
    inside: rangeFor({levels}, 4),
    outside: rangeFor({levels}, 6),
    plain: rangeFor({levels: []}, 3),
    unscored: rangeFor({levels}, null),
  };
  const six = [1, 2, 3, 4, 5, 6];
  out.keys = {
    three: keyToScore('3', six),
    nine: keyToScore('9', six),
    zeroOn: keyToScore('0', [0, 1, 2, 3, 4, 5]),
    zeroOff: keyToScore('0', six),
    letter: keyToScore('a', six),
    ten: keyToScore('0', [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10], '1'),
    oneAlone: keyToScore('1', [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]),
    tenOffScale: keyToScore('0', six, '1'),
  };
  // A held first digit is saved after the wait, unless another score was picked meanwhile.
  const heldAfterWait = replaced => {
    const saved = []; const timers = [];
    const hold = createHold({setTimer: fn => timers.push(fn), clearTimer: () => {}, save: radio => saved.push(radio.value)});
    const one = {value: '1', checked: true};
    hold.hold(one);
    one.checked = !replaced;
    timers[0]();
    return saved;
  };
  out.held = {kept: heldAfterWait(false), replaced: heldAfterWait(true)};
  const two = submitDialog({missing: [{title: 'Q1', block_title: 'Robot'}, {title: 'Q2', block_title: 'Team'}], progress: {scored: 3, total: 5}});
  const none = submitDialog({missing: [], progress: {scored: 5, total: 5}});
  out.dialog = {two, none};
  out.showRanges = [showRangesDefault(null), showRangesDefault('0'), showRangesDefault('1')];

  console.log(JSON.stringify(out));
})();
