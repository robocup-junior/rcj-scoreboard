// Whole-row navigation for <tr data-href>. The row's real <a> stays the
// keyboard / no-JS path; this widens the mouse and touch hit area without
// stealing clicks from interactive controls, and honours modifier/middle clicks.
(function () {
  "use strict";

  var INTERACTIVE = "a, button, input, select, textarea, label, [role='button']";

  function rowFor(target) {
    if (target.closest(INTERACTIVE)) return null;
    return target.closest("tr[data-href]");
  }

  function navigate(href, newTab) {
    if (newTab) window.open(href, "_blank", "noopener");
    else window.location.assign(href);
  }

  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0) return;
    var row = rowFor(e.target);
    if (!row) return;
    var href = row.getAttribute("data-href");
    if (!href) return;
    e.preventDefault();
    navigate(href, e.metaKey || e.ctrlKey || e.shiftKey);
  });

  document.addEventListener("auxclick", function (e) {
    if (e.button !== 1) return;
    var row = rowFor(e.target);
    if (!row) return;
    var href = row.getAttribute("data-href");
    if (href) {
      e.preventDefault();
      navigate(href, true);
    }
  });
})();
