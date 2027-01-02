// An open dashboard shows by itself that a live score dropped out (soccer.views.live
// LiveDropoutsView). It asks every 30 seconds while somebody can see it, and loads its to-dos again
// only when the answer changes. A card that somebody is using stays as it is until they are done.
(() => {
  "use strict";

  const EVERY = 30000;
  // The dashboard's filter replaces it, and runs this file again: then this run ends.
  const at = document.querySelector("[data-live-dropouts]");
  if (!at) return;
  const sorted = (keys) => JSON.stringify([...keys].sort());
  let known = sorted(JSON.parse(at.dataset.known)); // what the page shows
  let stopped = false;
  const waiting = new Map(); // the id of a card in use -> its new content
  let listCameOrWent = false; // the list of all to-dos: only a new page has it with its filter

  function inUse(card) {
    return (
      card.contains(document.activeElement) ||
      Boolean(
        card.querySelector('details[open], [aria-expanded="true"], dialog[open], :popover-open'),
      )
    );
  }

  function somebodyIsBusy() {
    return (
      document.activeElement !== document.body ||
      Boolean(document.querySelector("dialog[open], :popover-open"))
    );
  }

  function put() {
    if (!at.isConnected) return;
    for (const [id, fresh] of waiting) {
      const card = document.getElementById(id);
      if (card && inUse(card)) continue;
      waiting.delete(id);
      card?.replaceChildren(...fresh.childNodes); // the card itself stays folded or open
    }
    if (listCameOrWent && !somebodyIsBusy()) location.reload();
  }

  async function ask() {
    if (document.visibilityState !== "visible") return;
    put();
    const answer = await fetch(at.dataset.liveDropouts, {
      headers: { Accept: "application/json" }, // or a signed-out page gets the sign-in page
      signal: AbortSignal.timeout(EVERY),
    });
    stopped = [401, 403].includes(answer.status); // signed out, or no soccer results to look after
    if (!answer.ok) return;
    const now = sorted((await answer.json()).dropouts);
    if (now === known) return;
    const page = await fetch(location.href, { signal: AbortSignal.timeout(EVERY) });
    if (!page.ok || page.redirected) return;
    known = now;
    const fresh = new DOMParser().parseFromString(await page.text(), "text/html");
    listCameOrWent = !fresh.getElementById("todo-all") !== !document.getElementById("todo-all");
    for (const id of ["needs", "todo-all"]) {
      const card = fresh.getElementById(id);
      if (card) waiting.set(id, document.adoptNode(card));
    }
    put();
  }

  async function loop() {
    if (!at.isConnected) return;
    try {
      await ask();
    } catch {
      // Offline: ask again later.
    }
    if (!stopped) setTimeout(loop, EVERY);
  }

  setTimeout(loop, EVERY);
})();
