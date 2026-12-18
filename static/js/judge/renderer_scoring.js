/*
 * The Scoring page: its header and banners and the three fixed tiles, "f:sc_clock" (the run clock),
 * "f:sc_map" (the league's map with its tappable tiles, map_view.js) and "f:sc_runctl" (Undo,
 * History, Tick everything, the score so far, End of run or the link to Review and sign).
 * Registers RCJJudge.pages.scoring and RCJJudge.tiles["f:sc_*"].
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const U = J.util;
  const { esc, btn, linkBtn, pill, mmss } = U;

  J.tiles["f:sc_clock"] = (ctx) => `<div class="rj-card">${U.clockBlock(ctx, true)}</div>`;

  J.tiles["f:sc_map"] = (ctx) => {
    const lib = J.maps[ctx.b.league];
    return ctx.map && lib ? lib.html(ctx) : `<div class="rj-card rj-nomap"><p>This run has no map.</p></div>`;
  };

  J.tiles["f:sc_runctl"] = (ctx) => {
    const { b, s } = ctx;
    const done = U.ended(s);
    const last = ctx.design ? null : (ctx.undoLabel || null);
    const score = s.score || {};
    const shown = score.pending ? "…" : score.value == null ? "–" : score.value;
    const undo = btn(ctx, last ? `↶ Undo: ${esc(last)}` : "↶ Nothing to undo", { a: "undo" }, "rj-main rj-undo", { disabled: !last || done, aria: last ? `Undo: ${last}` : undefined, title: last ? `Undo: ${last}` : undefined });
    const tick = btn(ctx, "Tick everything", { a: "tick-all" }, "rj-main", { disabled: !b.perfect || done });
    const history = btn(ctx, `History${ctx.design ? "" : " · " + (s.events || []).length}`, { a: "history" }, "rj-main", { always: true });
    const end = done
      ? `${pill(`✓ Ended at ${mmss(s.clock.seconds)}`, "ok")}${linkBtn(ctx, "Review and sign →", ctx.run.urls.review, "rj-main rj-fill")}`
      : `${btn(ctx, "End of run", { a: "end" }, "rj-main rj-fill", { disabled: !(s.clock || {}).started_ms && !ctx.design })}<span class="rj-then">then Review and sign →</span>`;
    return `<div class="rj-card rj-runctl"><div class="rj-foot-row">${undo}${history}${tick}<span class="rj-score" role="status" aria-live="polite" aria-busy="${!!score.pending}"><span class="rj-k">Score so far</span> <b data-score>${esc(ctx.design ? "112" : shown)}</b></span></div><div class="rj-foot-row">${end}</div></div>`;
  };

  J.pages.scoring = (ctx) => {
    const { run, b, s } = ctx;
    const over = U.limitReached(b, s, ctx.nowMs());
    const back = !ctx.design && !ctx.frame && run.urls.start ? linkBtn(ctx, "← Start page", run.urls.start, "") : "";
    const startNote = !(s.clock || {}).started_ms && !ctx.design ? `<div class="rj-banner">The clock is not running. Start it when the team starts.</div>` : "";
    return `${U.head(ctx, run.team_name, U.runSub(run), U.syncPill(ctx), back)}${U.lockedBanner(ctx)}${startNote}${over ? `<div class="rj-banner is-bad">✕ Time is up. Press End of run to record it.</div>` : ""}${ctx.grid(ctx)}`;
  };
})(window);
