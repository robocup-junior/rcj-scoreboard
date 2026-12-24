/*
 * The judge log of one run, kept as events (spec D10, D117). The state is the judge log v2,
 * { v: 2, start, clock, inputs, controls, events }, and every change to it is an event
 *
 *   { seq, at, label, set: { path, from, to }, review }          one edit, or
 *   { seq, at, label, sets: [{ path, from, to }, ...], review }  several that belong together
 *
 * `to` / `from` null means the key is absent. Undo applies the inverse and appends an event of its
 * own (`undoes: <seq>`), so the list is the audit trail; events with `system` (the clock, the
 * start checks, the end of the run) are never undone this way; `server` events come from the server.
 * Redo applies what the last Undo took back again, as a new event (a new seq; the log only grows). The
 * redo stack lives in memory only: a reload, an adopted server copy or any new edit empties it.
 *
 * Every change is written to sessionStorage at once (a reload loses nothing once the run has
 * started) and sent with PUT urls.draft within about a second: one request in flight, retries with
 * a growing wait, and a refusal (4xx) stops the sending with a plain message. A final refusal (the run is
 * locked, the captain signed, the log is invalid, another tablet wrote) drops the tablet's copy, so a
 * reload carries on from the server's draft; any other (signed out) keeps it. The server's score is not
 * computed here.
 *
 * Browser: window.RCJJudge.Events.create(options).
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = J.Model;

  const LOG_KEYS = ["start", "clock", "inputs", "controls", "events"];
  const WAIT = 900;
  const STALE_PAGE = 10000; // how long after a page was drawn a save may still be one it did not see
  const STOPPED = {
    locked: "This run is locked. Nothing more can be saved.",
    captain_signed: "The captain has signed, so the latest entries were not saved. Reload to carry on from the saved copy.",
    moved: "Another tablet or tab saved other entries. Reload to carry on from them.",
    not_started: "Staff set this run to Not started, so the last entries were not saved.",
  };
  const SIGNED_OUT = "Not saved: you are signed out. Sign in again, then reload. Your entries are kept on this tablet.";
  const FINAL = ["locked", "captain_signed", "invalid_log", "moved", "not_started"]; // the refusals no later try can change
  // A request that hangs (a tablet losing the Wi-Fi) is given up, so it can be tried again.
  const giveUp = (ms) => (AbortSignal.timeout ? AbortSignal.timeout(ms) : undefined);

  const lastSeq = (events) => events.reduce((n, e) => Math.max(n, e.seq || 0), 0);
  const blank = () => ({ v: 2, start: { checks: {}, reasons: {} }, clock: {}, inputs: {}, controls: {}, events: [] });

  function normalise(log) {
    const out = blank();
    if (log && log.v === 2) LOG_KEYS.forEach((k) => { if (log[k] != null) out[k] = log[k]; });
    out.start.checks = out.start.checks || {};
    out.start.reasons = out.start.reasons || {};
    return out;
  }

  const clock = () => new Date();
  const timeText = (iso) => {
    const d = iso ? new Date(iso) : clock();
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
  };

  function create(opts) {
    const run = opts.run;
    const urls = run.urls;
    const key = `rcj-judge-log:${run.id}`;
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    // What the tablet remembers against what the server has: the one with more events wins. `acked` is
    // the last event the server confirmed to this tablet: a run shown as Not started that no longer has
    // it was reset by staff, so the copy would undo the reset and is dropped. A copy the server never
    // saw (a clock started offline) is kept and sent.
    let start = normalise(run.draft);
    const served = lastSeq(start.events);
    let acked = served;
    let ackedAt = 0; // the server's time of that confirmation
    let lost = false; // this tablet's unsent entries gave way to another's
    try {
      const kept = JSON.parse(root.sessionStorage.getItem(key) || "null");
      // Acknowledged events the server no longer has: staff reset the run. Not so for a started run's
      // save confirmed about when this page was drawn: a reload can read the run just before it is stored.
      if (kept && kept.acked > served && (run.status === "pending" || !(kept.ackedAt > run.now_ms - STALE_PAGE))) {
        lost = (kept.events || []).some((e) => e.seq > kept.acked);
        root.sessionStorage.removeItem(key);
      } else if (kept && kept.v === 2) {
        const same = (a, b) => !!a && !!b && a.seq === b.seq && a.at === b.at;
        // only a copy that starts with every event the server has: another tablet's entry at the same
        // number would else be shown over, and "Saved" said of an entry the server does not have
        if (!run.locked && start.events.every((e, i) => same(e, (kept.events || [])[i]))) start = normalise(kept);
        else if ((kept.events || []).some((k) => k.seq > (kept.acked || 0) && !start.events.some((e) => same(e, k)))) {
          lost = true;
          root.sessionStorage.removeItem(key); // said once
        }
      }
    } catch (e) { /* no storage, or not ours: the server's copy stands */ }
    const state = Object.assign(start, { sync: { state: "saved" } });
    const aheadOfServer = lastSeq(state.events) > served;

    const log = () => ({ v: 2, start: state.start, clock: state.clock, inputs: state.inputs, controls: state.controls, events: state.events });
    function remember() {
      if (dropped) return; // a refused copy must not come back after a reload
      try { root.sessionStorage.setItem(key, JSON.stringify({ ...log(), acked, ackedAt })); } catch (e) { /* storage full or off */ }
    }
    function drop() {
      dropped = true;
      try { root.sessionStorage.removeItem(key); } catch (e) { /* storage off */ }
    }
    function setSync(sync) {
      state.sync = sync;
      if (opts.onSync) opts.onSync(sync);
    }

    // --- sending --------------------------------------------------------------------------------

    let dirty = false, inflight = false, timer = null, failures = 0, stopped = false, dropped = false;

    async function send() {
      if (inflight || stopped) return !dirty;
      if (!dirty) return true;
      inflight = true;
      dirty = false;
      try {
        const sent = lastSeq(state.events);
        const response = await fetch(urls.draft, {
          method: "PUT", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRFToken": run.csrf },
          body: JSON.stringify(log()),
          signal: giveUp(10000),
        });
        if (response.ok) {
          const body = await response.json();
          failures = 0;
          acked = sent;
          ackedAt = Date.parse(body.saved_at);
          remember();
          if (!dirty) setSync({ state: "saved", at: timeText(body.saved_at) });
        } else if (response.status >= 400 && response.status < 500) {
          const body = await response.json().catch(() => ({}));
          stopped = true;
          if (FINAL.includes(body.error)) drop();
          const signedOut = response.status === 401 || response.status === 403;
          setSync({ state: "stopped", code: body.error, message: signedOut ? SIGNED_OUT : STOPPED[body.error] || body.message || "This run can no longer be saved." });
        } else {
          throw new Error(`server ${response.status}`);
        }
      } catch (e) {
        dirty = true;
        failures += 1;
        setSync({ state: "pending" });
        timer = setTimeout(send, Math.min(15000, 1000 * 2 ** (failures - 1)));
        return false;
      } finally {
        inflight = false;
      }
      if (dirty && !stopped) schedule(0);
      return !dirty && !stopped;
    }

    function schedule(wait) {
      if (stopped) return;
      dirty = true;
      clearTimeout(timer);
      timer = setTimeout(send, wait);
      if (state.sync.state !== "pending") setSync({ state: "pending" });
    }

    // Sends now and says whether the server has everything (a page change or a Submit waits for it).
    async function flush() {
      clearTimeout(timer);
      while (inflight) await sleep(50);
      if (stopped) return false;
      return send();
    }

    // --- changing -------------------------------------------------------------------------------

    function nextEvent(label, flags) {
      return Object.assign({ seq: lastSeq(state.events) + 1, at: opts.nowMs(), label }, flags);
    }

    // What Undo took back, newest last: { label, edits: [{ path, to }] } to apply again.
    const redoStack = [];

    // change: { label, edits: [{ path, to }] }; flags: { review, system }. Returns the event. Any edit
    // the score reads is new work, so the redo stack goes (the clock and the checks do not touch it).
    function apply(change, flags) {
      if (!(flags && flags.system)) redoStack.length = 0;
      return write(change, flags);
    }

    function write(change, flags) {
      const sets = change.edits.map(({ path, to }) => {
        const from = M.copy(M.get(state, path));
        M.set(state, path, to);
        return { path, from: from === undefined ? null : from, to: to === undefined ? null : M.copy(to) };
      });
      const event = nextEvent(change.label, flags);
      if (sets.length === 1) event.set = sets[0];
      else event.sets = sets;
      state.events.push(event);
      remember();
      schedule(WAIT);
      return event;
    }

    // An entry in the trail that changes nothing the score reads (or that was already applied).
    function note(label, flags) {
      const event = nextEvent(label, Object.assign({ system: true }, flags));
      state.events.push(event);
      remember();
      schedule(WAIT);
      return event;
    }

    const editsOf = (e) => e.sets || (e.set ? [e.set] : []);
    const undone = () => new Set(state.events.filter((e) => e.undoes).map((e) => e.undoes));

    function lastUndoable() {
      const gone = undone();
      for (let i = state.events.length - 1; i >= 0; i--) {
        const e = state.events[i];
        if (e.system || e.server || e.review || e.undoes || gone.has(e.seq) || !editsOf(e).length) continue;
        return e;
      }
      return null;
    }

    function undo() {
      const e = lastUndoable();
      if (!e) return null;
      const edits = editsOf(e).slice().reverse().map((x) => ({ path: x.path, to: x.from }));
      redoStack.push({ label: e.label, edits: editsOf(e).map((x) => ({ path: x.path, to: x.to })) });
      return write({ label: `Undid: ${e.label}`, edits }, { undoes: e.seq });
    }

    const redoLabel = () => (redoStack.length ? redoStack[redoStack.length - 1].label : null);

    function redo() {
      const next = redoStack.pop();
      return next ? write(next) : null;
    }

    // The server's copy of the log (after it added an event of its own): carry on from it.
    function adopt(draft) {
      const next = normalise(draft);
      LOG_KEYS.forEach((k) => { state[k] = next[k]; });
      acked = lastSeq(state.events);
      redoStack.length = 0;
      remember();
    }

    // The run is over (Submit, No show): the tablet's copy must not come back if staff reset it.
    function forget() {
      stopped = true;
      clearTimeout(timer);
      drop();
    }

    // A tablet that kept entries the server never got (a reload while offline) sends them now.
    if (aheadOfServer) schedule(0);
    return { state, log, apply, note, undo, redo, redoLabel, lastUndoable, adopt, flush, forget, lost, stopped: () => stopped };
  }

  J.Events = { create, lastSeq, giveUp };
})(window);
