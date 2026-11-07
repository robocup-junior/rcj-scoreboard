// Progressive-enhancement client-side live filter for the tournament-wide
// team access table of one document (documents.hub.DocumentTeamsView).
//
// Every team is always rendered server-side (no ?league=/?q= round-trip
// needed to see a different slice); the League pick list and team-name
// search <input> filter the already-rendered [data-team-row] rows
// instantly on every change/keystroke -- mirrors module_search.js's
// hide/show-by-substring pattern for the module registry table.
//
// With JS off: the "Filter" button (hidden once this script attaches)
// still round-trips through GET, and ?league=/?q= still pre-select the
// controls server-side -- just with no client-side narrowing, i.e. every
// team is always visible. Same content either way, just live vs. a
// button click.
(function () {
  "use strict";

  var searchInput = document.getElementById("filter-q");
  if (!searchInput) return;

  var rows = Array.prototype.slice.call(document.querySelectorAll("[data-team-row]"));
  if (rows.length === 0) return;

  var emptyRow = document.getElementById("team-filter-empty");
  var countEl = document.getElementById("team-filter-count");
  var filterButton = document.getElementById("team-filter-submit");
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

  // JS is filtering live now -- the GET/reload button is redundant.
  if (filterButton) filterButton.hidden = true;

  apply();
})();
