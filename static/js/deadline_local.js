/**
 * Adds the viewer's own reading to every `.deadline[data-deadline]` span when their zone
 * differs from the zone the deadline is shown in (P-M13): "Fri 7 Nov 23:59 AoE" becomes
 * "Fri 7 Nov 23:59 AoE · Sat 8 Nov 12:59 your time". `data-zone-offset` is the shown zone's
 * UTC offset in minutes at that instant; nothing changes when it equals the browser's.
 */
(function () {
  "use strict";
  function init() {
    document.querySelectorAll(".deadline[data-deadline]").forEach(function (node) {
      if (node.dataset.localized) return; // a page swapped in later scans the document again
      node.dataset.localized = "1";
      var when = new Date(node.dataset.deadline);
      if (isNaN(when.getTime())) return;
      var shown = parseInt(node.dataset.zoneOffset, 10);
      if (-when.getTimezoneOffset() === shown) return;
      var text = when.toLocaleString("en-GB", {
        weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
      });
      node.appendChild(document.createTextNode(" · " + text.replace(",", "") + " your time"));
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  document.addEventListener("content:swapped", init); // a page swapped in by tab_swap.js
})();
