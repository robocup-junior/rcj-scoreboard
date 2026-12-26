/*
 * The run clock (spec D9). The server's time (bundle.run.now_ms) fixes the tablet's offset, so the
 * clock reads the same on every tablet; the run starts at clock.started_ms (the server's time when
 * the judge pressed Start) and there is no pause or reset. The numbers in the page are plain text
 * nodes ([data-el] elapsed, [data-left] time left, [data-late] lateness) that tick quietly: no live
 * region speaks a changing second. At the limit one callback tells the page to draw its banner.
 *
 * Browser: window.RCJJudge.Clock.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});

  // A clock that reads the server's time: `serverNowMs` is the server's instant when the page loaded.
  function create(serverNowMs) {
    const offset = serverNowMs - Date.now();
    return { now: () => Date.now() + offset };
  }

  // Keeps the page's clock texts right once a second; `onLimit` fires once when the limit is reached
  // while the run is on, `onTick(now)` after every tick (the captain's minute).
  function watch(rootEl, options) {
    const U = J.util;
    const { clock, bundle, getState, onLimit, onTick } = options;
    const scheduled = bundle.run && bundle.run.scheduled_iso ? Date.parse(bundle.run.scheduled_iso) : 0;
    let reached = U.limitReached(bundle, getState(), clock.now()) || U.ended(getState());
    function tick() {
      const state = getState();
      const now = clock.now();
      const seconds = U.elapsed(bundle, state, now);
      rootEl.querySelectorAll("[data-el]").forEach((n) => { n.textContent = U.mmss(seconds); });
      if (bundle.limit != null) rootEl.querySelectorAll("[data-left]").forEach((n) => { n.textContent = U.mmss(bundle.limit - seconds); });
      if (scheduled) rootEl.querySelectorAll("[data-late]").forEach((n) => { n.textContent = U.lateText(scheduled, now); });
      if (!reached && U.limitReached(bundle, state, now)) {
        reached = true;
        if (onLimit) onLimit();
      }
      if (onTick) onTick(now);
    }
    const timer = setInterval(tick, 500);
    return { stop: () => clearInterval(timer), tick };
  }

  J.Clock = { create, watch };
})(window);
