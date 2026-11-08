// The header checkbox of a table with a column of row checkboxes (docs/DESIGN.md "Filters and
// tables"): <input type="checkbox" data-select-rows="teams"> in the <thead> ticks or unticks every
// row checkbox of that name in the same table that is shown (not hidden, not disabled). It reads
// as ticked when all of them are, and indeterminate when only some are.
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

  function refreshAll() {
    document.querySelectorAll("input[data-select-rows]").forEach(refresh);
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    if (!box.matches || !box.matches('input[type="checkbox"]')) return;
    if (box.hasAttribute("data-select-rows")) {
      rowsOf(box).forEach(function (row) { row.checked = box.checked; });
      box.indeterminate = false;
      return;
    }
    var table = box.closest("table");
    var header = table && table.querySelector('input[data-select-rows="' + box.name + '"]');
    if (header) refresh(header);
  });

  document.addEventListener("content:swapped", refreshAll);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", refreshAll);
  else refreshAll();
})();
