// Whole-row navigation for tables that mark rows with `data-href`.
//
// Progressive enhancement: each row still contains a real <a> (the
// keyboard-focusable, no-JS fallback). This handler widens the
// mouse/touch hit area to the entire row without stealing clicks from
// genuine interactive controls (links, buttons, form fields), and
// honours modifier / middle clicks by opening a new tab.
(function () {
  "use strict";

  var INTERACTIVE = "a, button, input, select, textarea, label, [role='button']";

  function rowFor(target) {
    // A click on a real interactive control keeps its native behaviour.
    if (target.closest(INTERACTIVE)) return null;
    return target.closest("tr[data-href]");
  }

  function navigate(href, newTab) {
    if (newTab) {
      window.open(href, "_blank", "noopener");
    } else {
      window.location.assign(href);
    }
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

  // Middle-click → new tab, matching normal-link expectations.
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
