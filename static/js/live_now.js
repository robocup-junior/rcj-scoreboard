// The matches being played, new every 3 seconds while somebody can see them (soccer.views
// .live_section LiveNowView). Only the table is asked for, not the page.
(() => {
  "use strict";

  const EVERY = 3000;
  const at = document.querySelector("[data-live-now]");
  if (!at) return;

  async function ask() {
    const answer = await fetch(at.dataset.liveNow, { signal: AbortSignal.timeout(10000) });
    if (!answer.ok || answer.redirected) return answer.status !== 403;
    const fresh = await answer.text();
    // A link that somebody stands on with the keyboard keeps its focus.
    const focused = at.contains(document.activeElement) && document.activeElement.href;
    at.innerHTML = fresh;
    if (focused) [...at.querySelectorAll("a")].find((link) => link.href === focused)?.focus();
    return true;
  }

  async function loop() {
    if (!at.isConnected) return; // another tab of the section
    let goOn = true;
    try {
      if (document.visibilityState === "visible") goOn = await ask();
    } catch {
      // Offline: ask again.
    }
    if (goOn) setTimeout(loop, EVERY);
  }

  setTimeout(loop, EVERY);
})();
