// Remembers which collapsible cards the user opened or collapsed ({% card remember=True id=… %}
// renders <details data-remember-key="id">). The choice lives in localStorage under the page's
// path and ?sport= plus the card's id, so a card stays as left after a reload and after leaving
// the page and coming back (also through tab_swap.js, which dispatches `content:swapped`).
// A card never touched keeps the state the server rendered.
(function () {
  "use strict";

  var SELECTOR = "details[data-remember-key]";

  function key(card) {
    return window.rcj.local.key("card", card.dataset.rememberKey);
  }

  function apply(root) {
    (root || document).querySelectorAll(SELECTOR).forEach(function (card) {
      var saved = window.rcj.local.get(key(card));
      if (saved === "open") card.open = true;
      else if (saved === "closed") card.open = false;
    });
  }

  // Only the user's own clicks (or Enter/Space, which click the summary) are saved: the `toggle`
  // event also fires when a card is parsed or restored, and must not overwrite the choice.
  document.addEventListener("click", function (event) {
    var summary = event.target.closest && event.target.closest("summary");
    var card = summary && summary.parentElement;
    if (!card || !card.matches(SELECTOR)) return;
    // The browser flips `open` after this handler.
    setTimeout(function () {
      window.rcj.local.set(key(card), card.open ? "open" : "closed");
    }, 0);
  });

  document.addEventListener("content:swapped", function (event) {
    apply(event.detail && event.detail.root);
  });

  apply(document);
})();
