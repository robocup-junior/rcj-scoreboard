// Client-side filter for the module registry table: #module-search-input
// hides [data-module-row] rows whose [data-search] text lacks the query,
// updates the "N of M" count and reveals the "no matches" row when empty.
(function () {
  "use strict";

  var input = document.getElementById("module-search-input");
  if (!input) return;

  var rows = Array.prototype.slice.call(document.querySelectorAll("[data-module-row]"));
  if (rows.length === 0) {
    // Nothing registered: the server-rendered empty state stands on its own.
    input.closest(".module-search").hidden = true;
    return;
  }

  var emptyRow = document.getElementById("module-search-empty");
  var countEl = document.getElementById("module-search-count");
  var total = rows.length;
  var haystacks = rows.map(function (row) {
    return (row.getAttribute("data-search") || "").toLowerCase();
  });

  function apply() {
    var query = input.value.trim().toLowerCase();
    var visible = 0;
    rows.forEach(function (row, i) {
      var match = query === "" || haystacks[i].indexOf(query) !== -1;
      row.hidden = !match;
      if (match) visible += 1;
    });
    if (emptyRow) emptyRow.hidden = visible !== 0;
    if (countEl) {
      countEl.hidden = query === "";
      countEl.textContent = query === "" ? "" : visible + " of " + total;
    }
  }

  input.addEventListener("input", apply);
  apply();
})();
