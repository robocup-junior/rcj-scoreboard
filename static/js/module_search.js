// Progressive-enhancement client-side filter for the module registry table.
// Targets #module-search-input: on each keystroke, show/hide rows tagged
// with [data-module-row] by testing the query against each row's
// [data-search] text (MAC + type + label + robot/team), case-insensitive
// substring. A live "N of M" count sits next to the box, and a hidden
// "no matches" row appears when a query filters everything out. With JS
// off the full server-rendered table is shown as-is.
(function () {
  "use strict";

  var input = document.getElementById("module-search-input");
  if (!input) {
    return;
  }

  var rows = Array.prototype.slice.call(
    document.querySelectorAll("[data-module-row]")
  );
  // Nothing registered yet: the server-rendered empty state stands on its
  // own, so there is nothing to filter and no need for the search UI.
  if (rows.length === 0) {
    input.closest(".module-search").hidden = true;
    return;
  }

  var emptyRow = document.getElementById("module-search-empty");
  var countEl = document.getElementById("module-search-count");
  var total = rows.length;

  // Precompute each row's lowercased haystack once so keystrokes only do
  // substring checks, not repeated DOM reads / case folding.
  var haystacks = rows.map(function (row) {
    return (row.getAttribute("data-search") || "").toLowerCase();
  });

  function apply() {
    var query = input.value.trim().toLowerCase();
    var visible = 0;

    rows.forEach(function (row, i) {
      var match = query === "" || haystacks[i].indexOf(query) !== -1;
      row.hidden = !match;
      if (match) {
        visible += 1;
      }
    });

    if (emptyRow) {
      emptyRow.hidden = visible !== 0;
    }

    if (countEl) {
      if (query === "") {
        countEl.hidden = true;
        countEl.textContent = "";
      } else {
        countEl.hidden = false;
        countEl.textContent = visible + " of " + total;
      }
    }
  }

  input.addEventListener("input", apply);
  apply();
})();
