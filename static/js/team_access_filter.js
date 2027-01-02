// Live filter for the team access table of one document (documents.hub.DocumentTeamsView).
// Every team is rendered server-side; the team-name search box hides and shows the [data-team-row]
// rows on every keystroke. This page filters on the client
// because its rows are forms with edits that a swapped page would lose. Without JS the Filter
// button (in a <noscript>) submits a GET and ?q= pre-fills the box; every team stays visible.
(function () {
  "use strict";

  var searchInput = document.getElementById("filter-q");
  if (!searchInput) return;

  var rows = Array.prototype.slice.call(document.querySelectorAll("[data-team-row]"));
  if (rows.length === 0) return;

  var emptyRow = document.getElementById("team-filter-empty");
  var countEl = document.querySelector("#team-access [data-card-count]");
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
    if (countEl) countEl.textContent = visible === total ? String(total) : interpolate(
      ngettext("%(shown)s of %(total)s team", "%(shown)s of %(total)s teams", total),
      { shown: visible, total: total }, true);
  }

  searchInput.addEventListener("input", apply);
  // Enter would reload the page and drop the edits in the rows; the list is already filtered.
  searchInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") event.preventDefault();
  });

  apply();
})();
