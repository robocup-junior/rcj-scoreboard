/*
 * "Try it" in the designer: the judge's taps on a private sample state, so an organizer can use the
 * screen they are building (steppers, Yes/No with its rules, map tiles, Undo and Redo, both
 * signatures and Submit) without a run. Nothing is logged, sent or scored; the score stays a dash. The same Model.tap the judge page uses
 * says what a tap changes.
 *
 *   const t = RCJJudge.Try.create({ bundle(), state(), page(), redraw() });
 *   t.handle(action); t.undoLabel(); t.redoLabel();
 *
 * Browser: window.RCJJudge.Try.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = J.Model;

  function create(env) {
    const undo = []; // { label, back: [{ path, to }], fwd: [{ path, to }] }
    const redo = []; // what Undo took back: the same entries
    // Signing acts on the sample state alone; the pads start empty with every Try it.
    env.state().sample = true;
    if (J.SignaturePad) J.pads = { judge: J.SignaturePad.create(), captain: J.SignaturePad.create() };

    // The signing section's taps; false for any other action.
    function signing(a, s) {
      const ui = s.ui, cap = a.role === "captain";
      const sign = (role, x) => { s.signatures = { ...s.signatures, [role]: x }; };
      const signature = (role, name, typed) => ({ name, typed, image_url: typed ? "" : J.pads[role].toDataURL() });
      switch (a.type) {
        case "input": ui[a.key] = a.value; break;
        case "typed": ui[cap ? "capTyped" : "judgeTyped"] = a.v === "1"; break;
        case "pad-clear": J.pads[a.role].clear(); // falls through
        case "pad": ui[cap ? "capDrawn" : "judgeDrawn"] = !J.pads[a.role].isEmpty(); break;
        case "cap-agree": ui.capAgrees = a.v === "1"; break;
        case "sign-judge": sign("judge", signature("judge", (ui.judgeTyped ? ui.judgeTypedText : ui.judgeName).trim(), !!ui.judgeTyped)); break;
        case "captain-sign": sign("captain", ui.capCannot
          ? { name: ui.capName.trim(), cannot_sign_reason: ui.capReason.trim() }
          : { ...signature("captain", (ui.capTyped ? ui.capTypedText : ui.capName).trim(), !!ui.capTyped), agrees: ui.capAgrees, comment: (ui.capComment || "").trim() }); break;
        case "unsign-captain":
          sign("captain", null);
          Object.assign(ui, { capAgrees: null, capComment: "", capCannot: false, capReason: "", capName: "", capTyped: false, capTypedText: "", capDrawn: false });
          J.pads.captain.clear();
          break;
        case "submit": s.submitted = true; break;
        default: return false;
      }
      return true;
    }

    // Applies a Model change to the sample state; false when there was none.
    function commit(change, redoing) {
      if (!change) return false;
      if (!redoing) redo.length = 0;
      const s = env.state();
      const back = change.edits.map((e) => ({ path: e.path, to: M.copy(M.get(s, e.path)) }));
      change.edits.forEach((e) => M.set(s, e.path, e.to));
      s.events.push({ label: change.label });
      undo.push({ label: change.label, back, fwd: change.edits.map((e) => ({ path: e.path, to: M.copy(e.to) })) });
      return true;
    }

    function handle(a) {
      const b = env.bundle();
      const s = env.state();
      // a field's "change" comes from the blur a redraw causes: "input" already took the value
      if (a.type === "input" && a.kind !== "input") return;
      if (signing(a, s)) {
        env.redraw();
        return;
      }
      if (a.type === "undo") {
        const u = undo.pop();
        if (!u) return;
        u.back.reverse().forEach((e) => M.set(s, e.path, e.to));
        s.events.pop();
        redo.push(u);
      } else if (a.type === "redo") {
        const u = redo.pop();
        if (u) commit({ label: u.label, edits: u.fwd }, true);
      } else if (a.type === "start-clock") {
        s.clock.started_ms = Date.now();
      } else {
        const t = M.tap(b, s, a, env.page());
        if (!t) return;
        if (t.set) Object.assign(s, t.set);
        commit(t.change);
      }
      env.redraw();
    }

    return { handle, undoLabel: () => (undo.length ? undo[undo.length - 1].label : null), redoLabel: () => (redo.length ? redo[redo.length - 1].label : null) };
  }

  J.Try = { create };
})(window);
