// The livestream overlay of a field (soccer.views.display.FieldOverlayView) stays open all day.
// Asks for the page again and shows its match when that is another one; the score and the clock
// in it are static/js/live_scores.js's, which runs after this file.
(() => {
  "use strict";

  const EVERY = 10000;
  const match = document.getElementById("overlay-match");
  let shown = match.innerHTML; // as the server sent it, without the score

  function take(page) {
    const now = page.getElementById("overlay-match")?.innerHTML ?? "";
    if (now === shown) return;
    shown = now;
    match.innerHTML = now;
    // overlay.css: nothing is live between two matches. (No :has(): OBS 30 does not know it.)
    match.classList.toggle("is-idle", !match.querySelector("[data-live]"));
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
