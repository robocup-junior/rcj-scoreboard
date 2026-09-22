// Whole-row navigation for <tr data-href>. The row's real <a> stays the
// keyboard / no-JS path; this widens the mouse and touch hit area without
// stealing clicks from interactive controls, and honours modifier/middle clicks.
(function () {
  "use strict";

  var INTERACTIVE = "a, button, input, select, textarea, label, [role='button']";

  function follow(e, newTab) {
    if (e.target.closest(INTERACTIVE)) return;
    var row = e.target.closest("tr[data-href]");
    var href = row && row.getAttribute("data-href");
    if (!href) return;
    e.preventDefault();
    if (newTab) window.open(href, "_blank", "noopener");
    else window.location.assign(href);
  }

  document.addEventListener("click", function (e) {
    if (!e.defaultPrevented && e.button === 0) follow(e, e.metaKey || e.ctrlKey || e.shiftKey);
  });
  document.addEventListener("auxclick", function (e) {
    if (e.button === 1) follow(e, true);
  });
})();
