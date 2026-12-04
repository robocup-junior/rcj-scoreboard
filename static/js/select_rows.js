// The header checkbox of a table with a column of row checkboxes (docs/DESIGN.md "Filters and
// tables"): <input type="checkbox" data-select-rows="teams"> in the <thead> ticks or unticks every
// row checkbox of that name in the same table that is shown (not hidden, not disabled). It reads
// as ticked when all of them are, and indeterminate when only some are.
//
// A bulk bar: an element [data-bulk-bar="<name>"] (the form of the bulk actions) is shown only while
// at least one row checkbox of that name is ticked, and its [data-bulk-count] reads "n selected"
// (a polite live region). [data-bulk-hint="<name>"] is the line shown instead while none is ticked.
// Without the script the bar stays as the page renders it (pages hide it in markup and show it
// again in a <noscript> style).
//
// Listeners sit on `document`, so they survive a page swapped in place (tab_swap.js); a table that
// arrives with ticked rows (back/forward) gets its header state at `content:swapped` and on load.
(function () {
  "use strict";

  function rowsOf(header) {
    var table = header.closest("table");
    if (!table) return [];
    var name = header.getAttribute("data-select-rows");
    return Array.prototype.filter.call(
      table.querySelectorAll('tbody input[type="checkbox"][name="' + name + '"]'),
      function (box) { return !box.disabled && !box.closest("[hidden]"); }
    );
  }

  function refresh(header) {
    var boxes = rowsOf(header);
    var ticked = boxes.filter(function (box) { return box.checked; }).length;
    header.checked = boxes.length > 0 && ticked === boxes.length;
    header.indeterminate = ticked > 0 && ticked < boxes.length;
    header.disabled = boxes.length === 0;
  }

  function updateBars() {
    document.querySelectorAll("[data-bulk-bar]").forEach(function (bar) {
      var name = bar.getAttribute("data-bulk-bar");
      var n = document.querySelectorAll('input[type="checkbox"][name="' + name + '"]:checked').length;
      bar.hidden = n === 0;
      bar.querySelectorAll("[data-bulk-count]").forEach(function (el) { el.textContent = n + " selected"; });
      document.querySelectorAll('[data-bulk-hint="' + name + '"]').forEach(function (el) { el.hidden = n > 0; });
      bar.dispatchEvent(new CustomEvent("bulk:change", { bubbles: true, detail: { count: n } }));
    });
  }

  function refreshAll() {
    document.querySelectorAll("input[data-select-rows]").forEach(refresh);
    updateBars();
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    if (!box.matches || !box.matches('input[type="checkbox"]')) return;
    if (box.hasAttribute("data-select-rows")) {
      rowsOf(box).forEach(function (row) { row.checked = box.checked; });
      box.indeterminate = false;
      updateBars();
      return;
    }
    var table = box.closest("table");
    var header = table && table.querySelector('input[data-select-rows="' + box.name + '"]');
    if (header) refresh(header);
    updateBars();
  });

  // Unselect all in a bulk bar: untick the rows and keep the focus on the table (the bar hides).
  document.addEventListener("click", function (event) {
    var clear = event.target.closest && event.target.closest("[data-bulk-clear]");
    var bar = clear && clear.closest("[data-bulk-bar]");
    if (!bar) return;
    var name = bar.getAttribute("data-bulk-bar");
    document.querySelectorAll('input[type="checkbox"][name="' + name + '"]:checked').forEach(function (box) {
      box.checked = false;
    });
    refreshAll();
    var header = document.querySelector('input[data-select-rows="' + name + '"]');
    if (header) header.focus();
  });

  document.addEventListener("content:swapped", refreshAll);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", refreshAll);
  else refreshAll();
})();
