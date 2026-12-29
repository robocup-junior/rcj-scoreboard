// The livestream overlay of a field (soccer.views.display.FieldOverlayView) stays open all day.
// Asks for the page again and shows its match when that is another one; the score and the clock
// in it are static/js/live_scores.js's, which runs after this file.
(() => {
  "use strict";

  const EVERY = 10000;
  const match = document.getElementById("overlay-match");
  const feed = document.querySelector("[data-live-feed]");
  let shown = match.innerHTML; // as the server sent it, without the score

  function take(page) {
    // A page open for more than a day needs a new pass for its next WebSocket.
    const pass = page.querySelector("[data-live-feed]")?.dataset.pass;
    if (feed && pass) feed.dataset.pass = pass;
    const now = page.getElementById("overlay-match")?.innerHTML ?? "";
    if (now === shown) return;
    shown = now;
    match.innerHTML = now;
    document.dispatchEvent(new Event("live:scan"));
  }

  async function look() {
    try {
      const signal = AbortSignal.timeout(EVERY);
      const answer = await fetch(location.href, { cache: "no-store", signal });
      // Not found, or the sign-in page: nothing here is public any more.
      if (answer.ok || answer.status === 404) {
        take(new DOMParser().parseFromString(await answer.text(), "text/html"));
      }
    } catch {
      // Offline: keep what is there.
    }
    setTimeout(look, EVERY);
  }

  setTimeout(look, EVERY);
})();
