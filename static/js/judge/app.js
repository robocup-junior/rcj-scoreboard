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
  const events = J.Events.create({ run, nowMs: clock.now, onSync: (sync) => J.Renderer.patchSync(host, sync) });
  const state = events.state;
  J.pads = { judge: J.SignaturePad.create(), captain: J.SignaturePad.create() };

  // --- state the page adds to the log ---------------------------------------------------------

  const rounds = M.rounds(bundle);
  const reach = Object.keys(bundle.controls).find((id) => bundle.controls[id].checkpoint);
  // The stretch the judge is on: the first one the checkpoint question has not been answered for.
  const open = rounds.find((r) => !reach || M.controlValue(state, reach, r.id) == null);
  state.round = (open || rounds[rounds.length - 1] || {}).id || null;
  state.selected_row = null;
  state.floor = 0;
  state.signatures = run.signatures || {};
  state.result = run.result || null;
  state.score = { value: run.result ? run.result.score : null, pending: false };
  state.ui = { edit: {}, asking: null, judgeName: (run.signatures.judge || {}).name || "", capLeft: 60 };

  const locked = !!run.locked;
  const signed = () => !!(state.signatures || {}).captain;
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
    }).catch(() => { throw new Error("Could not reach the server. Check the connection and try again."); });
    const json = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(json.message || "That did not work. Try again.");
      error.code = json.error;
      throw error;
    }
    return json;
  }

  // The server's number after every change (about 400 ms after the last one). Until it answers the
  // page draws the score as pending, never the number of an earlier answer; when it fails the page
  // says so and offers "Check again" (the "rescore" tap). Draws the page itself.
  let previewTimer = null, previewToken = 0;
  function refreshScore(wait) {
    if (page === "start") { draw(); return; }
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
        state.score = { value: result.score, pending: false };
        state.result = result;
      } catch (e) {
        if (token !== previewToken) return;
        state.score = { value: state.score.value, pending: false, error: e.message };
      }
      draw();
      if (refocus) {
        const next = host.querySelector('[data-a="rescore"], [data-a="captain-sign"]');
        if (next) next.focus();
      }
    }, wait == null ? 400 : wait);
  }

  // --- drawing ----------------------------------------------------------------------------------

  const view = J.Renderer.create(host, {
    bundle, mode: "judge", state, nowMs: clock.now, onAction: handle,
    undoLabel: () => { const e = U.ended(state) ? null : events.lastUndoable(); return e ? e.label : null; },
  });
  function draw() { view.setState(state); }
  view.setPage(page);
  J.Clock.watch(host, {
    clock, bundle, getState: () => state, onLimit: draw,
    onTick() {
      if (!state.ui.capOpen) return;
      const left = Math.max(0, 60 - Math.floor((clock.now() - state.ui.capStart) / 1000));
      if (left === state.ui.capLeft) return;
      state.ui.capLeft = left;
      if (left === 0) draw();
      else host.querySelectorAll("[data-cap]").forEach((n) => { n.textContent = left; });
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
    events.apply(change, Object.assign({ review: page === "review" }, flags));
    refreshScore();
    return true;
  }
  // A change that does not touch the score (start checks, the clock): logged, never undone.
  function logged(change) {
    if (readonly()) return false;
    events.apply(change, { system: true });
    draw();
    return true;
  }
  function scoringOpen() {
    if (page === "scoring" && U.ended(state)) {
      toast("The run has ended. Correct it in Review.");
      return false;
    }
    return true;
  }

  const roundOf = (id) => rounds.find((r) => r.id === id) || M.round(bundle, state);
  const row = (id, chip) => ((bundle.map || {}).chips || {})[chip].find((r) => r.id === id);
  const num = (v) => Number(v);

  function setChecks(edits, label) {
    return logged({ label, edits });
  }
  const checkEdits = (k, value, reason) => [
    { path: ["start", "checks", k], to: value },
    { path: ["start", "reasons", k], to: reason == null ? null : reason },
  ];

  async function navigate(url) { root.location.assign(url); }

  async function advance() {
    if (!(await events.flush())) return toast("Your entries are not saved yet. Try again in a moment.");
    try {
      const result = await post(run.urls.advance);
      await navigate(result.next || run.urls.scoring);
    } catch (e) { toast(e.message); }
  }

  async function noShow() {
    const limit = bundle.limit == null ? "" : `The run time is set to ${U.mmss(bundle.limit)} and the score to 0. `;
    if (!(await ask({ title: "Mark No show?", body: `${limit}The run is locked. This cannot be undone.`, ok: "Mark No show", danger: true }))) return;
    await events.flush();
    try {
      const result = await post(run.urls.no_show, {});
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

  async function tickAll() {
    if (!scoringOpen()) return;
    if (!(await ask({ title: "Tick everything?", body: "Everything on the map and every checkbox is marked as done: the best run this map allows. You can undo it.", ok: "Tick everything" }))) return;
    commit(M.perfectChange(bundle));
  }

  function showHistory() {
    const list = document.createElement("ul");
    const all = state.events.slice().reverse();
    all.forEach((e) => {
      const li = document.createElement("li");
      const at = events.atSeconds(e);
      li.textContent = `${at == null ? "Before the start" : U.mmss(at)} · ${e.label}${e.review ? " · Corrected in review" : ""}`;
      list.appendChild(li);
    });
    if (!all.length) list.textContent = "Nothing yet.";
    ask({ title: "History", body: list, cancel: "Close" });
  }

  function parseTime(text) {
    const m = /^\s*(\d{1,3}):?(\d{2})\s*$/.exec(text);
    return m ? Number(m[1]) * 60 + Number(m[2]) : null;
  }

  // --- signing ----------------------------------------------------------------------------------

  const ui = state.ui;
  const sigText = (role) => (role === "judge" ? [ui.judgeTyped, ui.judgeTypedText] : [ui.capTyped, ui.capTypedText]);

  async function signJudge() {
    const [typed, text] = sigText("judge");
    const name = (typed ? text : ui.judgeName).trim();
    if (!(await events.flush())) return toast("Your entries are not saved yet. Try again in a moment.");
    try {
      const result = await post(run.urls.sign, { role: "judge", name, image: typed ? "" : J.pads.judge.toDataURL() });
      state.signatures = result.signatures;
      draw();
    } catch (e) { toast(e.message); }
  }

  async function signCaptain() {
    const body = ui.capCannot
      ? { role: "captain", name: (ui.capName || "").trim(), cannot_sign_reason: (ui.capReason || "").trim() }
      : { role: "captain", name: (ui.capTyped ? ui.capTypedText : ui.capName || "").trim(), image: ui.capTyped ? "" : J.pads.captain.toDataURL(), agrees: ui.capAgrees === true, comment: (ui.capComment || "").trim() };
    if (!(await events.flush())) return toast("Your entries are not saved yet. Try again in a moment.");
    try {
      const result = await post(run.urls.sign, body);
      state.signatures = result.signatures;
      ui.capOpen = false;
      draw();
    } catch (e) { toast(e.message); }
  }

  async function unsignCaptain() {
    if (!(await ask({ title: "Remove the captain's signature?", body: "The captain will have to sign again after your changes.", ok: "Remove signature", cancel: "Keep it", danger: true }))) return;
    if (!(await events.flush())) return toast("Your entries are not saved yet. Try again in a moment.");
    try {
      const result = await post(run.urls.unsign_captain);
      events.adopt(result.draft);
      state.signatures = result.signatures;
      Object.assign(ui, { capAgrees: null, capComment: "", capCannot: false, capReason: "", capName: "", capTyped: false, capTypedText: "", capDrawn: false });
      J.pads.captain.clear();
      refreshScore();
    } catch (e) { toast(e.message); }
  }

  async function submit() {
    if (!(await ask({ title: "Submit this run?", body: "Submit locks the run. Only the committee or an organizer can reopen it.", ok: "Submit run" }))) return;
    if (!(await events.flush())) return toast("Your entries are not saved yet. Try again in a moment.");
    try {
      await post(run.urls.submit, { log: events.log() });
      events.forget();
      await navigate(run.urls.review);
    } catch (e) { toast(e.message); }
  }

  const UI_TEXT = ["judgeName", "judgeTypedText", "capComment", "capReason", "capName", "capTypedText"];

  // --- every tap --------------------------------------------------------------------------------

  function handle(a) {
    const b = bundle;
    switch (a.type) {
      case "el": {
        if (!scoringOpen()) return;
        const el = b.screen.elements.find((e) => e.id === a.id);
        const r = roundOf(a.round);
        if (commit(M.elementEdit(b, state, el, r, a.op)) && a.op === "yes" && el.link && el.link.control && M.advances(b, el.link.control, true) && page === "scoring") {
          const next = rounds[rounds.findIndex((x) => x.id === r.id) + 1];
          if (next) { state.round = next.id; draw(); }
        }
        return;
      }
      case "clear-answer":
        if (scoringOpen()) commit(M.clearAnswer(b, state, a.id, roundOf(a.round)));
        return;
      case "ended":
        if (scoringOpen()) commit(M.endedEdit(b, state, roundOf(a.round), a.how));
        return;
      case "round":
        if (a.id) { state.round = a.id; draw(); }
        return;
      case "chip": {
        if (!scoringOpen()) return;
        const r = row(a.id, a.chip);
        const name = M.rowName(b, a.chip, r);
        const change = M.rowToggle(b, state, r, name);
        const cur = M.round(b, state);
        if (change) commit(change);
        if (!change || M.rowFields(b, r).numbers.length || b.league === "maze") { state.selected_row = r.tile; draw(); }
        if (change && cur && r.round && r.round !== cur.id) {
          const on = change.edits[0].to;
          toast(`${name} is in stretch ${M.roundNumber(b, rounds.find((x) => x.id === r.round))}. ${on ? "Counted" : "Removed"}.`);
        }
        return;
      }
      case "row":
        if (scoringOpen()) { const r = row(a.id, a.chip); commit(M.rowToggle(b, state, r, M.rowName(b, a.chip, r))); }
        return;
      case "row-step":
        if (scoringOpen()) { const r = row(a.id, a.chip); commit(M.rowStep(b, state, r, a.key, num(a.d), M.rowName(b, a.chip, r))); }
        return;
      case "select-tile":
        state.selected_row = a.id || null;
        draw();
        return;
      case "floor": state.floor = num(a.id); state.selected_row = null; draw(); return;
      case "undo":
        if (scoringOpen() && !signed() && events.undo()) refreshScore();
        return;
      case "history": showHistory(); return;
      case "tick-all": tickAll(); return;
      case "end": endGame(); return;
      case "start-clock": startClock(); return;
      case "no-show": noShow(); return;
      case "advance": advance(); return;
      case "check-ok": setChecks(checkEdits(a.k, "ok"), `${checkName(a.k)}: correct`); return;
      case "check-undo": setChecks(checkEdits(a.k, null), `${checkName(a.k)}: confirmation taken back`); return;
      case "check-ask": ui.asking = a.k || null; draw(); return;
      case "check-bad": {
        const reason = J.Renderer.REASONS[a.k][num(a.i)];
        ui.asking = null;
        setChecks(checkEdits(a.k, "bad", reason), `${checkName(a.k)}: not correct (${reason})`);
        return;
      }
      case "check-all": {
        const edits = J.Renderer.checksFor(run).map(([k]) => k).filter((k) => state.start.checks[k] !== "bad" && state.start.checks[k] !== "ok" && !J.Renderer.photoMissing(run, k)).flatMap((k) => checkEdits(k, "ok"));
        if (edits.length) setChecks(edits, "All checks: correct");
        return;
      }
      case "check-again":
        logged({ label: `${checkName(a.k)}: checked again`, edits: checkEdits(a.k, null) });
        events.flush().then(() => root.location.reload());
        return;
      case "insp-again": root.location.reload(); return;
      case "edit": ui.edit[a.id] = !ui.edit[a.id]; draw(); return;
      case "input": input(a); return;
      case "typed": ui[a.role === "judge" ? "judgeTyped" : "capTyped"] = a.v === "1"; draw(); return;
      case "pad": ui[a.role === "judge" ? "judgeDrawn" : "capDrawn"] = !J.pads[a.role].isEmpty(); draw(); return;
      case "pad-clear": J.pads[a.role].clear(); ui[a.role === "judge" ? "judgeDrawn" : "capDrawn"] = false; draw(); return;
      case "sign-judge": signJudge(); return;
      case "captain-open": ui.capOpen = true; ui.capStart = clock.now(); ui.capLeft = 60; refreshScore(0); return;
      case "rescore": refreshScore(0); return;
      case "captain-close": ui.capOpen = false; draw(); return;
      case "cap-agree": ui.capAgrees = a.v === "1"; draw(); return;
      case "captain-sign": signCaptain(); return;
      case "unsign-captain": unsignCaptain(); return;
      case "submit": submit(); return;
      default:
    }
  }

  const checkName = (k) => ({ name: "Team name", team: "Team photo", robot: "Robot photo" })[k];

  function input(a) {
    // Typing already stored the text; the "change" a redraw triggers by blurring the field must not redraw again, inside the redraw.
    if (UI_TEXT.includes(a.key)) { if (a.kind === "input") { ui[a.key] = a.value; draw(); } return; }
    if (a.key === "capCannot") { ui.capCannot = a.value; draw(); return; }
    if (a.key === "time" && a.kind === "change") {
      const seconds = parseTime(a.value);
      if (seconds == null) { toast("Enter the time as mm:ss."); draw(); return; }
      const capped = bundle.limit != null ? Math.min(seconds, bundle.limit) : seconds;
      const now = (state.clock || {}).seconds;
      if (capped !== now) commit({ label: `Time ${U.mmss(now || 0)} → ${U.mmss(capped)}`, edits: [{ path: ["clock", "seconds"], to: capped }] });
      else draw();
    }
  }
})(window);
