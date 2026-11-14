// Runs the shipped static/js/portal_submit.js and portal_form.js helpers without a DOM: the
// warning schedule on a fake clock, the Submit dialog's texts, and the page closing at the
// deadline with the unsaved text kept for the copy box.
const path = require('node:path');
const {warningText, createDeadlineWatch, submitDialog} =
  require(path.resolve(__dirname, '../../../static/js/portal_submit.js'));
const {createAutosave} = require(path.resolve(__dirname, '../../../static/js/autosave.js'));
const {createCloser, formatUnsaved, preview, isBlank} =
  require(path.resolve(__dirname, '../../../static/js/portal_form.js'));

function fakeClock(startMs) {
  const clock = {t: startMs, timers: []};
  clock.now = () => clock.t;
  clock.setTimer = (fn, ms) => { clock.timers.push({at: clock.t + ms, fn, live: true}); return clock.timers.length - 1; };
  clock.clearTimer = id => { clock.timers[id].live = false; };
  clock.advance = ms => {
    const end = clock.t + ms;
    for (;;) {
      const due = clock.timers.filter(x => x.live && x.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      due.live = false;
      clock.t = due.at;
      due.fn();
    }
    clock.t = end;
  };
  return clock;
}

const out = {};
const MIN = 60000;

// 20 minutes before the deadline by the server's clock; the browser's clock is an hour fast.
const server = Date.parse('2026-11-13T10:00:00Z');
const deadline = server + 20 * MIN;
const clock = fakeClock(server + 60 * MIN);
const events = [];
createDeadlineWatch({
  deadlineMs: deadline, serverNowMs: server, now: clock.now,
  setTimer: clock.setTimer, clearTimer: clock.clearTimer,
  onTier: m => events.push(['tier', m, Math.round((deadline - (clock.now() - 60 * MIN)) / MIN)]),
  onDeadline: () => events.push(['deadline']),
});
clock.advance(5 * MIN - 1);
out.beforeFifteen = events.length;
clock.advance(1);       // 15 minutes left
clock.advance(5 * MIN); // 10
clock.advance(5 * MIN); // 5
clock.advance(3 * MIN); // 2
clock.advance(2 * MIN); // the deadline
out.events = events;

// Opening the page inside a tier shows that tier at once and schedules the rest.
const late = fakeClock(server);
const lateEvents = [];
createDeadlineWatch({
  deadlineMs: server + 7 * MIN, serverNowMs: server, now: late.now,
  setTimer: late.setTimer, clearTimer: late.clearTimer,
  onTier: m => lateEvents.push(m), onDeadline: () => lateEvents.push('deadline'),
});
out.openedInside = lateEvents.slice();
late.advance(10 * MIN);
out.afterwards = lateEvents;

// A deadline that has passed, or is weeks away, starts nothing.
const gone = fakeClock(server);
let started = 0;
const count = () => { started += 1; };
createDeadlineWatch({deadlineMs: server - 1, serverNowMs: server, now: gone.now, setTimer: count, clearTimer() {}, onTier: count, onDeadline: count});
createDeadlineWatch({deadlineMs: server + 40 * 24 * 60 * MIN, serverNowMs: server, now: gone.now, setTimer: count, clearTimer() {}, onTier: count, onDeadline: count});
out.started = started;

// The watch can be stopped.
const stopClock = fakeClock(server);
const stopEvents = [];
const watch = createDeadlineWatch({deadlineMs: server + 30 * MIN, serverNowMs: server, now: stopClock.now,
  setTimer: stopClock.setTimer, clearTimer: stopClock.clearTimer, onTier: m => stopEvents.push(m), onDeadline: () => stopEvents.push('d')});
watch.stop();
stopClock.advance(60 * MIN);
out.stopped = stopEvents;

// After a sleep (timers never ran) a resync shows the tier that applies now, then the deadline.
const sleepClock = fakeClock(server);
const sleepEvents = [];
const sleeper = createDeadlineWatch({deadlineMs: server + 20 * MIN, serverNowMs: server, now: sleepClock.now,
  setTimer: sleepClock.setTimer, clearTimer: sleepClock.clearTimer, onTier: m => sleepEvents.push(m), onDeadline: () => sleepEvents.push('deadline')});
sleepClock.t += 14 * MIN; // the machine slept; no timer fired
sleeper.resync();
sleeper.resync(); // a second resync shows nothing new
sleepClock.t += 7 * MIN;
sleeper.resync();
sleeper.resync();
out.afterSleep = sleepEvents;

// The banner text.
const base = {minutes: 15, unsubmitted: true, deadline: 'Fri 7 Nov 23:59 AoE', acceptLate: false, penalty: 0};
out.textUnsubmitted = warningText(base);
out.textSubmitted = warningText({...base, unsubmitted: false, minutes: 5});
out.textLate = warningText({...base, acceptLate: true, penalty: 20, minutes: 2});
out.textLateNoPenalty = warningText({...base, acceptLate: true});

// The Submit dialog.
const dlg = {name: 'TDP', missing: [], changed: false, deadline: 'Mon 23 Nov 23:59 AoE', policy: 'closed', penalty: 0, late: false, share: false};
out.missing = submitDialog({...dlg, missing: [{question_id: 'q1', title: 'Describe your robot', block_title: 'Robot'}, {question_id: 'q2', title: 'Video', block_title: ''}]});
out.ready = submitDialog(dlg);
out.readyChanged = submitDialog({...dlg, changed: true});
out.readyAcceptLate = submitDialog({...dlg, policy: 'accept_late', penalty: 10});
out.readyAcceptLatePast = submitDialog({...dlg, policy: 'accept_late', penalty: 10, late: true});
out.readyNoDeadline = submitDialog({...dlg, deadline: ''});

// The page closing: the unsaved answers are read before the page locks.
const order = [];
let copied = null;
const close = createCloser({
  collect: () => { order.push('collect'); return [{title: 'Describe your robot', text: 'Fast and small'}, {title: 'Video', text: 'https://x.org'}]; },
  stop: () => order.push('stop'),
  lock: () => order.push('lock'),
  showCopy: (text, n) => { order.push('show'); copied = [text, n]; },
});
close();
close();
out.closeOrder = order;
out.copied = copied;
out.formatEmpty = formatUnsaved([]);

// The conflict preview of a rich-text answer is plain text, cut at 140 characters.
out.previewHtml = preview('<p>Fast &amp; <b>small</b></p><ul><li>one</li><li>two</li></ul>');
out.previewLong = preview('<p>' + 'a'.repeat(200) + '</p>').length;
out.previewEmpty = preview('<p><br></p>');

// Blank answers: an empty editor wrapper is blank, an image-only answer is not.
out.blankWrapper = isBlank('<p><br></p>');
out.blankImage = isBlank('<p><img src="/a/b.png"></p>');

// The page hands `saver.flushAll` on unbound (Submit flushes with it).
const flushSent = [];
const flusher = createAutosave({
  send: (qid, value) => { flushSent.push([qid, value]); return Promise.resolve({status: 200, data: {revision: 'r', saved_at: 'x', conflict: false}}); },
  getDelay: () => 5, setTimer: () => 0, clearTimer() {},
});
flusher.init('a', '', '');
flusher.change('a', 'typed', false);
const {flushAll} = flusher;
flushAll().then(() => {
  out.unboundFlush = flushSent;
  console.log(JSON.stringify(out));
});
