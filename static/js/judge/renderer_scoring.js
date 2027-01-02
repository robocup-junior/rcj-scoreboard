/*
 * The Scoring page: its header and banners and the three fixed tiles, "f:sc_clock" (the run clock), "f:sc_stretches" (Line: the stretch numbers, below the clock),
 * "f:sc_map" (the league's map with its tappable tiles, map_view.js) and "f:sc_runctl" (Undo, Redo,
 * the score so far, End of run or the link to Review and sign).
 * Registers RCJJudge.pages.scoring and RCJJudge.tiles["f:sc_*"].
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const U = J.util;
  const { esc, btn, linkBtn, pill, mmss } = U;

  J.tiles["f:sc_clock"] = (ctx) => `<div class="rj-card">${U.clockBlock(ctx, true)}</div>`;

  J.tiles["f:sc_stretches"] = (ctx) => J.blocks.stretchStrip(ctx);

  J.tiles["f:sc_map"] = (ctx) => J.maps.view(ctx);

  J.tiles["f:sc_runctl"] = (ctx) => {
    const { s } = ctx;
    const done = U.ended(s);
    const last = ctx.design ? null : (ctx.undoLabel || null);
    const again = ctx.design ? null : (ctx.redoLabel || null);
    const score = s.score || {};
    const shown = score.pending ? "…" : score.value == null ? "–" : score.value;
    const say = (verb, label, off) => ({ aria: label ? `${verb}: ${label}` : `Nothing to ${verb.toLowerCase()}`, title: label ? `${verb}: ${label}` : `Nothing to ${verb.toLowerCase()}`, disabled: !label || off });
    const undo = btn(ctx, "↶ Undo", { a: "undo" }, "rj-undo", say("Undo", last, done));
    const redo = btn(ctx, "↷ Redo", { a: "redo" }, "rj-redo", say("Redo", again, done));
    const review = () => linkBtn(ctx, "Review and sign →", ctx.run.urls.review, "rj-main rj-fill");
    // A typed score stands without a clock or entries: Review must be reachable without making any.
    const typed = !ctx.design && !(s.clock || {}).started_ms && (ctx.run.status === "scored" || !!((ctx.run.draft || {}).hand_scored));
    const end = done
      ? `${pill(`✓ Ended at ${mmss(s.clock.seconds)}`, "ok")}${review()}`
      : `${btn(ctx, "End of run", { a: "end" }, "rj-main rj-fill", { disabled: !(s.clock || {}).started_ms && !ctx.design })}${typed ? review() : `<span class="rj-then">then Review and sign →</span>`}`;
    return `<div class="rj-card rj-runctl"><div class="rj-foot-row">${undo}${redo}<span class="rj-score" role="status" aria-live="polite" aria-busy="${!!score.pending}"><span class="rj-k">Score so far</span> <b data-score>${esc(ctx.design ? "112" : shown)}</b>${score.error && score.value != null ? ` ${pill("not updated", "warn")}` : ""}</span></div><div class="rj-foot-row">${end}</div></div>`;
  };

  J.pages.scoring = (ctx) => {
    const { run, b, s } = ctx;
    const over = U.limitReached(b, s, ctx.nowMs());
    const back = !ctx.design && !ctx.frame && run.urls.start ? linkBtn(ctx, "← Start page", run.urls.start, "") : "";
    const startNote = !(s.clock || {}).started_ms && !ctx.design ? `<div class="rj-banner">The clock is not running. Start it when the team starts.</div>` : "";
    const strip = ((s.ui || {}).strip && !ctx.design)
      ? `<div class="rj-strip" role="status"><span>✓ ${esc(s.ui.strip.text)}</span>${btn(ctx, "↶ Undo", { a: "undo" }, "rj-secondary")}</div>` : "";
    // On the judge's page one banner's height is always kept (the slot), so the page does not jump when a banner comes or goes.
    const banner = `${startNote}${over ? `<div class="rj-banner is-bad">✕ Time is up. Press End of run to record it.</div>` : ""}`;
    return ctx.screen(`${U.head(run.team_name, U.runSub(run), U.syncPill(ctx), back)}${U.lockedBanner(ctx)}${ctx.design ? `${strip}${banner}` : `<div class="rj-slot">${strip || banner}</div>`}${ctx.grid(ctx)}`);
  };
})(window);
