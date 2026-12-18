/*
 * "Try it" in the designer: the judge's taps on a private sample state, so an organizer can use the
 * screen they are building (steppers, Yes/No with its rules, map tiles, Undo, Tick everything) without a
 * run. Nothing is logged, sent or scored; the score stays a dash. The same Model.tap the judge page uses
 * says what a tap changes.
 *
 *   const t = RCJJudge.Try.create({ bundle(), state(), page(), redraw() });
 *   t.handle(action); t.undoLabel();
 *
 * Browser: window.RCJJudge.Try.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = J.Model;

  function create(env) {
    const undo = []; // { label, back: [{ path, to }] }

    // Applies a Model change to the sample state; false when there was none.
    function commit(change) {
      if (!change) return false;
      const s = env.state();
      const back = change.edits.map((e) => ({ path: e.path, to: M.copy(M.get(s, e.path)) }));
      change.edits.forEach((e) => M.set(s, e.path, e.to));
      s.events.push({ label: change.label });
      undo.push({ label: change.label, back });
      return true;
    }

    function handle(a) {
      const b = env.bundle();
      const s = env.state();
      if (a.type === "undo") {
        const u = undo.pop();
        if (!u) return;
        u.back.reverse().forEach((e) => M.set(s, e.path, e.to));
        s.events.pop();
      } else if (a.type === "tick-all") {
        commit(M.perfectChange(b));
      } else if (a.type === "start-clock") {
        s.clock.started_ms = Date.now();
      } else {
        const t = M.tap(b, s, a, env.page());
        if (!t) return;
        if (t.set) Object.assign(s, t.set);
        if (commit(t.change) && t.after) Object.assign(s, t.after);
      }
      env.redraw();
    }

    return { handle, undoLabel: () => (undo.length ? undo[undo.length - 1].label : null) };
  }

  J.Try = { create };
})(window);
