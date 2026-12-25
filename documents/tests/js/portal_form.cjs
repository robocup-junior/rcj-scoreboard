// Runs the shipped static/js/portal_form.js against fakes: the autosave delay, flush on blur and
// the "Changed by someone else" note on the one question that conflicted.
const path = require('node:path');
const {createAutosave} = require(path.resolve(__dirname, '../../../static/js/autosave.js'));
const {createNotes} = require(path.resolve(__dirname, '../../../static/js/portal_form.js'));

function fakeEl() {
  return {hidden: true, className: '', children: [], listeners: {}, _text: '',
    set textContent(v) { this._text = v; this.children = []; },
    get textContent() { return this._text + this.children.map(c => c.textContent).join(''); },
    appendChild(c) { this.children.push(c); },
    setAttribute() {},
    addEventListener(k, f) { this.listeners[k] = f; }};
}
const doc = {createElement: fakeEl};

const timers = [];
const sent = [];
let delay = 3;
let reply = () => ({status: 200, body: {revision: 'r1', saved_at: '2026-11-13T10:44:00Z', conflict: false, current: null}});
const notes1 = fakeEl(), notes2 = fakeEl();
const notes = createNotes({doc, noteFor: qid => ({q1: notes1, q2: notes2}[qid]), useTheirs() {}, formatTime: () => '10:44'});
let refused = '';
const saver = createAutosave({
  send: (qid, value, base) => { sent.push([qid, value, base]); return Promise.resolve(reply(qid)); },
  getDelay: () => delay,
  setTimer: (fn, ms) => { timers.push({fn, ms}); return timers.length - 1; },
  clearTimer: id => { if (timers[id]) timers[id].fn = null; },
  on: {conflict: notes.conflict, error: notes.error, refused: m => { refused = m; }},
});

(async () => {
  const out = {};
  saver.init('q1', '', 'r0');
  saver.init('q2', '', '');

  // The delay comes from the setting, read when the change happens.
  saver.change('q1', '<p>hi</p>', false);
  delay = 10;
  saver.change('q2', 'x', false); // a second timer, 10 s
  out.timers = timers.map(t => t.ms).slice(0, 1).concat(timers[1].ms);
  out.sentBeforeTimer = sent.length;
  timers[0].fn();
  await saver.flushAll();
  out.sentAfterTimer = sent.slice(0, 1);

  // Blur: flush sends at once and cancels the pending timer.
  sent.length = 0;
  saver.init('q3', '', '');
  saver.change('q3', 'unsent', false);
  const pendingTimer = timers.length - 1;
  await saver.flush('q3');
  out.flushed = sent.slice();
  out.timerCancelled = timers[pendingTimer].fn === null;

  // An unchanged value is not sent.
  sent.length = 0;
  saver.change('q1', '<p>hi</p>', true);
  out.unchanged = sent.length;

  // A conflict marks that question only.
  reply = qid => ({status: 200, body: {revision: 'r2', saved_at: '2026-11-13T10:44:00Z', conflict: qid === 'q1', current: '<p>theirs</p>'}});
  saver.change('q1', '<p>mine</p>', true);
  saver.change('q2', 'again', true);
  await saver.flushAll();
  out.note1Hidden = notes1.hidden;
  out.note2Hidden = notes2.hidden;
  out.note1Text = notes1.textContent;

  // The deadline passed: 409 stops autosave.
  reply = () => ({status: 409, body: {error: 'closed'}});
  saver.change('q1', '<p>late</p>', true);
  await saver.flushAll();
  out.refused = refused;
  sent.length = 0;
  saver.change('q1', '<p>later</p>', true);
  out.afterRefusal = sent.length;

  // An archived tournament answers 423: the same stop, with its own wording.
  const archivedSent = [];
  const archivedSaver = createAutosave({
    send: (qid, value, base) => { archivedSent.push(qid); return Promise.resolve({status: 423, body: {}}); },
    getDelay: () => 1, setTimer: () => 0, clearTimer() {},
    on: {refused: m => { out.archivedMessage = m; }},
  });
  archivedSaver.init('a', '', 'r0');
  await archivedSaver.change('a', 'one', true);
  await archivedSaver.change('a', 'two', true);
  out.archivedSent = archivedSent.length;


  // Failures that are not the answer's fault are retried with growing waits; a 400 is not.
  const t2 = [];
  const sent2 = [];
  const states = [];
  let next = () => ({status: 500, body: {}});
  const s2 = createAutosave({
    send: (qid, value, base) => { sent2.push([qid, value, base]); return Promise.resolve(next()); },
    getDelay: () => 2,
    setTimer: (fn, ms) => { t2.push({fn, ms}); return t2.length - 1; },
    clearTimer: id => { if (t2[id]) t2[id].fn = null; },
    on: {state: st => states.push(st)},
  });
  s2.init('a', '', 'r0');
  await s2.change('a', 'v1', true);
  out.retryWait1 = t2[t2.length - 1].ms; // 2 s
  t2[t2.length - 1].fn();
  await new Promise(r => setTimeout(r, 0));
  out.retryWait2 = t2[t2.length - 1].ms; // 4 s
  out.sent500 = sent2.length;
  next = () => ({status: 403, body: {}});
  t2[t2.length - 1].fn();
  await new Promise(r => setTimeout(r, 0));
  out.finalState = states[states.length - 1]; // "auth"
  next = () => ({status: 200, body: {revision: 'r9', saved_at: 'x', conflict: false}});
  t2[t2.length - 1].fn();
  await new Promise(r => setTimeout(r, 0));
  out.recovered = states[states.length - 1];
  out.revisionAfterRetry = sent2[sent2.length - 1][2];

  next = () => ({status: 400, body: {error: 'bad'}});
  sent2.length = 0;
  await s2.change('a', 'bad value', true);
  await s2.flush('a');
  out.rejectedSentOnce = sent2.length;
  out.rejectedState = states[states.length - 1];

  // Two quick edits: the second save waits for the first and carries the revision it returned.
  let release;
  const s3sent = [];
  const s3 = createAutosave({
    send: (qid, value, base) => {
      s3sent.push([value, base]);
      return s3sent.length === 1
        ? new Promise(res => { release = () => res({status: 200, body: {revision: 'rev-1', saved_at: 'x', conflict: false}}); })
        : Promise.resolve({status: 200, body: {revision: 'rev-2', saved_at: 'x', conflict: false}});
    },
    getDelay: () => 1, setTimer: () => 0, clearTimer() {},
  });
  s3.init('a', '', 'rev-0');
  s3.change('a', 'one', true);
  s3.change('a', 'two', true);
  out.concurrentSends = s3sent.length;
  release();
  await s3.flushAll();
  await new Promise(r => setTimeout(r, 0));
  out.chained = s3sent;

  // An expired session: fetch followed the redirect to the login page (200 HTML). rcj.api
  // answers 401, so the autosave reports "auth" and never records a save.
  const lastStates = [];
  const sent3 = [];
  globalThis.document = {querySelector: () => ({getAttribute: () => 'tok'})};
  const rcj = require(path.resolve(__dirname, '../../../static/js/rcj.js'));
  globalThis.fetch = (url, init) => { sent3.push(init.headers['X-CSRFToken']); return Promise.resolve({status: 200, redirected: true, json: () => Promise.reject(new Error('html'))}); };
  const s4 = createAutosave({
    send: (qid, value, base) => rcj.api.post('/answer/', {question_id: qid, value, base_revision: base}),
    getDelay: () => 1, setTimer: () => 0, clearTimer() {},
    on: {state: st => lastStates.push(st), saved: () => { out.savedOnExpiry = true; }},
  });
  s4.init('a', '', 'r0');
  await s4.change('a', 'text', true);
  out.expiredState = lastStates[lastStates.length - 1];
  out.expiredSent = sent3;
  out.expiredSaved = out.savedOnExpiry === true;

  console.log(JSON.stringify(out));
})();
