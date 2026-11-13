// Runs the shipped static/js/portal_form.js against fakes: the autosave delay, flush on blur and
// the "Changed by someone else" note on the one question that conflicted.
const path = require('node:path');
const {createAutosave, createNotes} = require(path.resolve(__dirname, '../../../static/js/portal_form.js'));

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
let reply = () => ({status: 200, data: {revision: 'r1', saved_at: '2026-11-13T10:44:00Z', conflict: false, current: null}});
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
  reply = qid => ({status: 200, data: {revision: 'r2', saved_at: '2026-11-13T10:44:00Z', conflict: qid === 'q1', current: '<p>theirs</p>'}});
  saver.change('q1', '<p>mine</p>', true);
  saver.change('q2', 'again', true);
  await saver.flushAll();
  out.note1Hidden = notes1.hidden;
  out.note2Hidden = notes2.hidden;
  out.note1Text = notes1.textContent;

  // The deadline passed: 409 stops autosave.
  reply = () => ({status: 409, data: {error: 'closed'}});
  saver.change('q1', '<p>late</p>', true);
  await saver.flushAll();
  out.refused = refused;
  sent.length = 0;
  saver.change('q1', '<p>later</p>', true);
  out.afterRefusal = sent.length;

  console.log(JSON.stringify(out));
})();
