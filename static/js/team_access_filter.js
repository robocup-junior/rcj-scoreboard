// Progressive-enhancement client-side live filter for the tournament-wide
// team access table of one document (documents.hub.DocumentTeamsView).
//
// Every team is always rendered server-side (no ?league=/?q= round-trip
// needed to see a different slice); the League pick list and team-name
// search <input> filter the already-rendered [data-team-row] rows
// instantly on every change/keystroke -- mirrors module_search.js's
// hide/show-by-substring pattern for the module registry table.
//
// This page filters on the client because its rows are forms with edits
// that a swapped page would lose. With JS off: the "Filter" button (in a
// <noscript>) round-trips through GET, and ?q= still pre-selects the box
// server-side -- just with no client-side narrowing, i.e. every team is
// always visible.
(function () {
  "use strict";

  var searchInput = document.getElementById("filter-q");
  if (!searchInput) return;

  var rows = Array.prototype.slice.call(document.querySelectorAll("[data-team-row]"));
  if (rows.length === 0) return;

  var emptyRow = document.getElementById("team-filter-empty");
  var countEl = document.getElementById("team-filter-count");
  var total = rows.length;

  function apply() {
    var query = searchInput.value.trim().toLowerCase();
    var visible = 0;

    rows.forEach(function (row) {
      var match = !query || row.getAttribute("data-search").indexOf(query) !== -1;
      row.hidden = !match;
      if (match) visible += 1;
    });

    if (emptyRow) emptyRow.hidden = visible !== 0;
    if (countEl) countEl.textContent = visible === total ? String(total) : visible + " / " + total;
  }

  searchInput.addEventListener("input", apply);
  // Enter would reload the page and drop the edits in the rows; the list is already filtered.
  searchInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") event.preventDefault();
  });

  apply();
})();
