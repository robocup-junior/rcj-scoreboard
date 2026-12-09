// A <details data-popover> is a small menu: it closes on Escape (focus goes back to its summary)
// and when a click or the focus (Tab) lands outside it. Delegated on the document, so a filter bar that tab_swap.js
// swaps in keeps working.
(function () {
  "use strict";

  var SELECTOR = "details[data-popover][open]";

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    var open = document.querySelector(SELECTOR + ":focus-within") || document.querySelector(SELECTOR);
    if (!open) return;
    open.open = false;
    var summary = open.querySelector("summary");
    if (summary) summary.focus();
  });

  function closeOutside(event) {
    document.querySelectorAll(SELECTOR).forEach(function (details) {
      if (!details.contains(event.target)) details.open = false;
    });
  }
  document.addEventListener("click", closeOutside);
  document.addEventListener("focusin", closeOutside);
})();
