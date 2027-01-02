/*
 * The judge page of one run (Start, Scoring or Review; the server's shell says which in
 * #judge-app data-page and hands over the bundle as JSON in #judge-bundle). Owns the state (events.js),
 * turns every tap the renderer reports into a change of the log, asks the server for the number
 * (POST preview: the score is never worked out here, D117), and moves between the pages with plain
 * links to bundle.run.urls.
 *
 * Browser only; nothing is exported.
 */
(function (root) {
  "use strict";

  const J = root.RCJJudge;
  const M = J.Model;
  const U = J.util;
  const host = document.getElementById("judge-app");
  const dataEl = document.getElementById("judge-bundle");
  if (!host || !dataEl) return;

  const bundle = JSON.parse(dataEl.textContent);
  const run = bundle.run;
  const page = host.dataset.page || bundle.page || "start";
  const clock = J.Clock.create(run.now_ms);
  // Saving stopped for good: the pill says why, and a dialog offers the reload once.
  let offered = false;
  function onSync(sync) {
    U.patchSync(host, sync);
    if (sync.state !== "stopped" || offered) return;
    offered = true;
    // A Not started run has nothing to carry on with here: whatever the judge answers, the Start page is next.
    if (sync.code === "not_started") {
      ask({ title: "Not saved", body: sync.message, ok: "Go to Start", cancel: false }).then(() => root.location.assign(run.urls.start));
      return;
    }
    ask({ title: "Not saved", body: sync.message, ok: "Reload", cancel: "Not now" }).then((yes) => { if (yes) root.location.reload(); });
  }
  const events = J.Events.create({ run, nowMs: clock.now, onSync });
  const state = events.state;
  state.nowMs = clock.now; // the flows read the server's time (flow_eval.js), not the tablet's
  const notSaved = () => toast(events.stopped() ? state.sync.message : "Your entries are not saved yet. Try again in a moment.");
  J.pads = { judge: J.SignaturePad.create(), captain: J.SignaturePad.create() };

  // --- state the page adds to the log ---------------------------------------------------------

  const rounds = M.rounds(bundle);
  const reach = Object.keys(bundle.controls).find((id) => bundle.controls[id].checkpoint);
  // The stretch the judge is on: the first one the checkpoint question has not been answered for.
  const open = rounds.find((r) => !reach || M.controlValue(state, reach, r.id) == null);
  state.round = (open || rounds[rounds.length - 1] || {}).id || null;
  // The flows' part of the state (the stretch, the groups a tile was switched to) is rebuilt from the log's events.
  // A log with no flow events starts on the stretch found above; `flow.round` always holds the stretch, so
  // an advance has a "from" to go back to.
  function syncFlow() {
    J.Flow.restore(state);
    if (!state.flow.round && state.round) state.flow.round = state.round;
  }
  syncFlow();
  state.selected_row = null;
  state.floor = 0;
  state.signatures = run.signatures || {};
  if (events.lost) ask({ title: "Entries not kept", body: "This run changed on the server, so this tablet's unsent entries were not kept. Check the run.", ok: "OK", cancel: false });
  state.result = run.result || null;
  state.score = { value: run.result ? run.result.score : null, pending: false };
  state.ui = { edit: {}, asking: null, judgeName: (run.signatures.judge || {}).name || "" };

  const locked = !!run.locked;
  const signed = () => !!(state.signatures || {}).captain;
  let signing = false; // a signature is on its way: no second one, and no change under it
  const SAVING_SIGNATURE = "A signature is being saved. Try again in a moment.";
  const readonly = () => locked;

  // --- small UI: a toast and confirm dialogs ----------------------------------------------------

  let toastTimer = null;
  function toast(text) {
    document.querySelectorAll(".rj-toast").forEach((n) => n.remove());
    const n = document.createElement("div");
    n.className = "rj rj-toast";
    n.setAttribute("role", "status");
    n.textContent = text;
    document.body.appendChild(n);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => n.remove(), 3500);
  }

  // Resolves true when the judge confirms. `body` is plain text or a node.
  function ask({ title, body, ok, cancel, danger }) {
    return new Promise((resolve) => {
      const d = document.createElement("dialog");
      d.className = "rj rj-dialog";
      d.setAttribute("aria-label", title);
      const content = document.createElement("div");
      const h = document.createElement("h2");
      h.textContent = title;
      content.appendChild(h);
      if (typeof body === "string") {
        const p = document.createElement("p");
        p.textContent = body;
        content.appendChild(p);
      } else if (body) content.appendChild(body);
      const row = document.createElement("div");
      row.className = "rj-dialog-btns";
      const button = (text, cls, value) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = `rj-btn rj-main ${cls}`;
        b.textContent = text;
        b.onclick = () => { d.close(); resolve(value); };
        return b;
      };
      if (cancel !== false) row.appendChild(button(cancel || "Cancel", "", false));
      if (ok) row.appendChild(button(ok, danger ? "rj-danger" : "rj-fill", true));
      content.appendChild(row);
      d.appendChild(content);
      d.addEventListener("cancel", () => resolve(false));
      d.addEventListener("close", () => { d.remove(); });
      document.body.appendChild(d);
      d.showModal();
    });
  }

  // --- talking to the server --------------------------------------------------------------------

  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": run.csrf },
      body: JSON.stringify(body || {}),
      signal: J.Events.giveUp(20000),
    }).catch(() => { throw new Error("Could not reach the server. Check the connection and try again."); });
    const json = await response.json().catch(() => ({}));
    if (!response.ok) {
      const said = { 401: "You are signed out. Sign in again, then reload.", 423: "This tournament is archived, so nothing can be changed." };
      const error = new Error(json.message || said[response.status] || "That did not work. Try again.");
      error.code = json.error;
      throw error;
    }
    return json;
  }

  // The server's number after every change (about 400 ms after the last one). Until it answers the
  // page draws the score as pending, never the number of an earlier answer; when it fails the page
  // says so and offers "Check again" (the "rescore" tap). Draws the page itself.
  let previewTimer = null, previewToken = 0;
  let answered = null; // the score and time of the last answer
  function refreshScore(wait) {
    // A locked run keeps the stored result the bundle carries: a new calculation could differ from it.
    if (page === "start" || locked) { draw(); return; }
    const token = ++previewToken; // an older reply that lands during the wait is dropped
    // A redraw drops the focus: a judge who pressed "Check again" gets it back on the button that follows.
    const refocus = !!(document.activeElement && document.activeElement.dataset && document.activeElement.dataset.a === "rescore");
    state.score = { value: state.score.value, pending: true };
    draw();
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      try {
        const result = await post(run.urls.preview, { log: events.log() });
        if (token !== previewToken) return;
        const seen = `${result.score}|${result.time_seconds}`;
        if (answered !== null && answered !== seen) dropCaptain();
        answered = seen;
        state.score = { value: result.score, pending: false, stored: result.stored };
        state.result = result;
      } catch (e) {
        if (token !== previewToken) return;
        state.score = { value: state.score.value, pending: false, error: e.message };
      }
      draw();
      if (refocus) {
        const next = host.querySelector('[data-a="rescore"]');
        if (next) next.focus();
      }
    }, wait == null ? 400 : wait);
  }

  // --- drawing ----------------------------------------------------------------------------------

  const view = J.Renderer.create(host, {
    bundle, mode: "judge", state, nowMs: clock.now, onAction: handle,
    undoLabel: () => { const e = U.ended(state) ? null : events.lastUndoable(); return e ? e.label : null; },
    redoLabel: () => (U.ended(state) ? null : events.redoLabel()),
  });
  // A draw replaces every control, so it waits while one is in use: a finger or the mouse is down (the
  // click would be lost, a signature stroke cut), a text is being composed (Japanese, Chinese, Korean
  // input), or a new run time is half typed.
  let holding = false, composing = false, owed = false, release = null;
  const typingTime = () => {
    const f = document.activeElement;
    return !!(f && f.dataset && f.dataset.in === "time" && f.value !== f.defaultValue);
  };
  function draw() {
    owed = holding || composing || typingTime();
    if (!owed) view.setState(state);
  }
  // Typing and drawing change only whether a sign button is on: no redraw, so the field and the pad stay.
  function followSigning() {
    host.querySelectorAll('[data-a="sign-judge"], [data-a="captain-sign"]').forEach((n) => { n.disabled = !J.canSign[n.dataset.a](state); });
  }
  const redrawOwed = () => { if (owed) draw(); };
  function letGo(wait) {
    clearTimeout(release);
    release = setTimeout(() => { holding = false; redrawOwed(); }, wait);
  }
  host.addEventListener("pointerdown", () => { clearTimeout(release); holding = true; }, true);
  // The click follows the release of the pointer, in a later task on a touch screen: hold until it came.
  ["pointerup", "pointercancel"].forEach((type) => root.addEventListener(type, () => { if (holding) letGo(400); }, true));
  root.addEventListener("click", () => { holding = false; letGo(0); }, true);
  host.addEventListener("compositionstart", () => { composing = true; });
  host.addEventListener("compositionend", () => { composing = false; redrawOwed(); });
  host.addEventListener("focusout", () => setTimeout(redrawOwed, 0));
  view.setPage(page);
  let timeSig = J.Flow.timeSignature(bundle, state, clock.now());
  J.Clock.watch(host, {
    clock, bundle, getState: () => state, onLimit: draw,
    onTick(now) {
      const sig = J.Flow.timeSignature(bundle, state, now);
      if (sig !== timeSig) { timeSig = sig; refreshScore(); }
    },
  });
  if (page !== "start") refreshScore(0);

  // --- changes ----------------------------------------------------------------------------------

  // Applies a change from the Model (or null: nothing to do). Corrections in Review are marked.
  function commit(change, flags) {
    if (!change) return false;
    if (readonly()) {
      toast("This run is locked. Only the committee or an organizer can reopen it.");
      return false;
    }
    if (signed()) {
      toast("The captain's signature is on this run. Remove it first to change anything.");
      return false;
    }
    if (signing) { toast(SAVING_SIGNATURE); return false; } // it is a signature of the entries as they are
    state.ui.strip = null;
    events.apply(change, Object.assign({ review: page === "review" }, flags));
    dropCaptain();
    refreshScore();
    return true;
  }
  // A change that does not touch the score (start checks, the clock): logged, never undone.
  function logged(change) {
    if (readonly()) return false;
    events.apply(change, { system: true });
    refreshScore(); // rules may read the clock; the Start page only draws
    return true;
  }
  function scoringOpen() {
    if (page === "scoring" && U.ended(state)) {
      toast("The run has ended. Correct it in Review.");
      return false;
    }
    return true;
  }

  const num = (v) => Number(v);

  // The taps that change what the judge entered or what the page shows of it (Model.tap): the change is
  // logged, page state (stretch, open tile, floor) is set, a toast says what happened.
  const ENTRY_TAPS = ["el", "clear-answer", "tile", "row", "row-step", "unswitch"];
  // "Stretch 1 closed · Undo": told after a flow advances the stretch, until the judge's next tap (Undo takes
  // it back).
  function tapped(a) {
    const t = M.tap(bundle, state, a, page);
    if (!t) return false;
    if (ENTRY_TAPS.includes(a.type) && !scoringOpen()) return true;
    if (t.set) Object.assign(state, t.set);
    const done = commit(t.change);
    if (done && t.toast) toast(t.toast);
    if (done && t.strip) { state.ui.strip = { text: t.strip }; draw(); } // refreshScore drew before the strip was set
    if (!done || !t.change) draw();
    return true;
  }

  function setChecks(edits, label) {
    return logged({ label, edits });
  }
  const checkEdits = (k, value, reason) => [
    { path: ["start", "checks", k], to: value },
    { path: ["start", "reasons", k], to: reason == null ? null : reason },
  ];

  async function navigate(url) { root.location.assign(url); }

  const lastEvent = () => events.log().events.at(-1) || null;

  async function advance() {
    if (!(await events.flush())) return notSaved();
    try {
      const result = await post(run.urls.advance, { generation: events.generation });
      await navigate(result.next || run.urls.scoring);
    } catch (e) { toast(e.message); }
  }

  async function noShow() {
    const limit = bundle.limit == null ? "" : `The run time is set to ${U.mmss(bundle.limit)} and the score to 0. `;
    if (!(await ask({ title: "Mark No show?", body: `${limit}The run is locked. This cannot be undone.`, ok: "Mark No show", danger: true }))) return;
    if (!(await events.flush())) return notSaved();
    try {
      const result = await post(run.urls.no_show, { generation: events.generation, last: lastEvent() });
      events.forget();
      await navigate(result.next || run.urls.schedule);
    } catch (e) { toast(e.message); }
  }

  async function startClock() {
    if (!(await ask({ title: "Start the clock?", body: "Once started it cannot be paused or reset.", ok: "Start clock", cancel: "Not yet" }))) return;
    logged({ label: "Clock started", edits: [{ path: ["clock", "started_ms"], to: Math.round(clock.now()) }] });
  }

  async function endGame() {
    if (!(state.clock || {}).started_ms) return toast("Start the clock first.");
    const seconds = Math.floor(U.elapsed(bundle, state, clock.now()));
    if (!(await ask({ title: `End the run at ${U.mmss(seconds)}?`, body: "The time is recorded and scoring stops. You can still correct items in Review.", ok: "End of run", cancel: "Keep scoring" }))) return;
    logged({ label: `Run ended at ${U.mmss(seconds)}`, edits: [{ path: ["clock", "seconds"], to: seconds }] });
  }

  function parseTime(text) {
    const m = /^\s*(\d{1,3}):?(\d{2})\s*$/.exec(text);
    return m ? Number(m[1]) * 60 + Number(m[2]) : null;
  }

  // --- signing ----------------------------------------------------------------------------------

  const ui = state.ui;
  const sigText = (role) => (role === "judge" ? [ui.judgeTyped, ui.judgeTypedText] : [ui.capTyped, ui.capTypedText]);

  async function sign(body) {
    if (signing) return;
    signing = true;
    try {
      if (!(await events.flush())) return notSaved();
      const result = await post(run.urls.sign, { ...body, generation: events.generation, last: lastEvent() });
      state.signatures = result.signatures;
      draw();
    } catch (e) {
      if (e.code === "score_changed") {
        if (body.role === "captain") dropCaptain(); // the answer was to another score
        refreshScore(0);
      }
      toast(e.message);
    } finally { signing = false; }
  }

  function signJudge() {
    const [typed, text] = sigText("judge");
    const name = (typed ? text : ui.judgeName).trim();
    sign({ role: "judge", name, image: typed ? "" : J.pads.judge.toDataURL() });
  }

  function signCaptain() {
    const body = ui.capCannot
      ? { role: "captain", name: (ui.capName || "").trim(), cannot_sign_reason: (ui.capReason || "").trim() }
      : { role: "captain", name: (ui.capTyped ? ui.capTypedText : ui.capName || "").trim(), image: ui.capTyped ? "" : J.pads.captain.toDataURL(), agrees: ui.capAgrees === true, comment: (ui.capComment || "").trim() };
    // the numbers the captain read: a typed score or time staff change meanwhile is refused
    sign({ ...body, score: (state.score || {}).value, time_seconds: (state.result || {}).time_seconds });
  }

  async function unsignCaptain() {
    if (!(await ask({ title: "Remove the captain's signature?", body: "The captain will have to sign again after your changes.", ok: "Remove signature", cancel: "Keep it", danger: true }))) return;
    if (!(await events.flush())) return notSaved();
    try {
      const result = await post(run.urls.unsign_captain);
      events.adopt(result.draft);
      syncFlow();
      state.signatures = result.signatures;
      clearCaptain();
      refreshScore();
    } catch (e) { toast(e.message); }
  }

  // The captain's answer, signature and pad: nothing of them carries over to a next try.
  function clearCaptain() {
    Object.assign(ui, { capAgrees: null, capComment: "", capCannot: false, capReason: "", capName: "", capTyped: false, capTypedText: "", capDrawn: false, capDropped: false });
    J.pads.captain.clear();
  }

  // An answer belongs to the score and entries it was given to: when they change, ask again.
  function dropCaptain() {
    const filled = ui.capAgrees != null || ui.capCannot || ui.capComment || ui.capReason || ui.capName || ui.capTypedText || !J.pads.captain.isEmpty();
    if (signed() || !filled) return;
    clearCaptain();
    ui.capDropped = true;
    toast(J.CAPTAIN_DROPPED);
  }

  async function submit() {
    if (!(await ask({ title: "Submit this run?", body: "Submit locks the run. Only the committee or an organizer can reopen it.", ok: "Submit run" }))) return;
    if (!(await events.flush())) return notSaved();
    try {
      await post(run.urls.submit, { log: events.log() });
      events.forget();
      await navigate(run.urls.review);
    } catch (e) {
      toast(e.message);
      if (e.code === "score_changed") refreshScore(0);
    }
  }

  const UI_TEXT = ["judgeName", "judgeTypedText", "capComment", "capReason", "capName", "capTypedText"];

  // --- every tap --------------------------------------------------------------------------------

  function handle(a) {
    if (tapped(a)) return;
    switch (a.type) {
      case "undo":
        state.ui.strip = null;
        if (scoringOpen() && !signed() && !signing && events.undo()) { dropCaptain(); refreshScore(); }
        return;
      case "redo":
        if (scoringOpen() && !signed() && !signing && events.redo()) { dropCaptain(); refreshScore(); }
        return;
      case "end": endGame(); return;
      case "start-clock": startClock(); return;
      case "no-show": noShow(); return;
      case "advance": advance(); return;
      case "check-ok": setChecks(checkEdits(a.k, "ok"), `${checkName(a.k)}: correct`); return;
      case "check-undo": setChecks(checkEdits(a.k, null), `${checkName(a.k)}: confirmation taken back`); return;
      case "check-ask": ui.asking = a.k || null; draw(); return;
      case "check-bad": {
        const reason = J.start.REASONS[a.k][num(a.i)];
        ui.asking = null;
        setChecks(checkEdits(a.k, "bad", reason), `${checkName(a.k)}: not correct (${reason})`);
        return;
      }
      case "check-all": {
        const edits = a.k.split(",").flatMap((k) => checkEdits(k, "ok")); // the open checks the screen asks
        if (edits.length) setChecks(edits, "All checks: correct");
        return;
      }
      case "check-again":
        logged({ label: `${checkName(a.k)}: checked again`, edits: checkEdits(a.k, null) });
        events.flush().then((saved) => (saved ? root.location.reload() : notSaved()));
        return;
      case "insp-again": root.location.reload(); return;
      case "edit": ui.edit[a.id] = !ui.edit[a.id]; draw(); return;
      case "input": input(a); return;
      case "typed": ui[a.role === "judge" ? "judgeTyped" : "capTyped"] = a.v === "1"; draw(); return;
      case "pad": ui[a.role === "judge" ? "judgeDrawn" : "capDrawn"] = !J.pads[a.role].isEmpty(); followSigning(); return;
      case "pad-clear": J.pads[a.role].clear(); ui[a.role === "judge" ? "judgeDrawn" : "capDrawn"] = false; draw(); return;
      case "sign-judge": signJudge(); return;
      case "rescore": refreshScore(0); return;
      case "cap-agree": ui.capAgrees = a.v === "1"; draw(); return;
      case "captain-sign": signCaptain(); return;
      case "unsign-captain": unsignCaptain(); return;
      case "submit": submit(); return;
      default:
    }
  }

  const checkName = (k) => ({ name: "Team name", team: "Team photo", robot: "Robot photo" })[k];

  function input(a) {
    if (UI_TEXT.includes(a.key)) {
      if (a.kind !== "input") return;
      ui[a.key] = a.value;
      if (a.key.endsWith("TypedText")) host.querySelector(`[data-in="${a.key}"]`).previousElementSibling.innerHTML = J.typedName(a.value);
      followSigning();
      return;
    }
    if (a.key === "capCannot") { ui.capCannot = a.value; draw(); return; }
    if (a.key === "time" && a.kind === "change") {
      const field = host.querySelector('[data-in="time"]');
      if (field) field.defaultValue = field.value; // taken in: the page may draw again
      const seconds = parseTime(a.value);
      if (seconds == null) { toast("Enter the time as mm:ss."); draw(); return; }
      const capped = bundle.limit != null ? Math.min(seconds, bundle.limit) : seconds;
      const now = (state.clock || {}).seconds;
      if (capped !== now) commit({ label: `Time ${U.mmss(now || 0)} → ${U.mmss(capped)}`, edits: [{ path: ["clock", "seconds"], to: capped }] });
      else draw();
    }
  }
})(window);
