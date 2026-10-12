// Volunteer form: show only the role groups of the two picked preferred leagues.
// General roles (empty data-role-group) always stay. Server-side validation repeats
// this rule, so the page works with JS off — every group is simply visible.
(function () {
  "use strict";

  var selects = document.querySelectorAll("#id_league_choice_1, #id_league_choice_2");
  var groups = document.querySelectorAll("fieldset[data-role-group]");
  if (!selects.length || !groups.length) return;

  function apply() {
    var picked = [];
    selects.forEach(function (select) {
      if (select.value) picked.push(select.value);
    });
    groups.forEach(function (group) {
      var league = group.dataset.roleGroup;
      // Before any league is picked, show everything rather than an empty form.
      var visible = !league || !picked.length || picked.indexOf(league) !== -1;
      group.hidden = !visible;
      if (!visible) {
        group.querySelectorAll('input[type="checkbox"]').forEach(function (box) {
          box.checked = false;
        });
      }
    });
  }

  selects.forEach(function (select) {
    select.addEventListener("change", apply);
  });
  apply();
})();

// Volunteer table and grid: autosave a row as soon as its league or roles change, and
// keep the role checkboxes in step with the assigned league (general roles when none is
// set). Without JS both post through the "Save table" fallback button.
(function () {
  "use strict";

  var table = document.querySelector("[data-volunteer-table]");
  if (!table) return;
  var url = table.dataset.volunteerTable;
  var isGrid = table.hasAttribute("data-volunteer-grid");
  var csrf = document.querySelector('meta[name="csrf-token"]');

  function note(message, level) {
    if (window.rcjToast) window.rcjToast(message, { level: level });
  }

  function rowOf(node) {
    return node.closest("tr");
  }

  // The table picks the league in a select; the grid in a column of checkboxes.
  function pickedLeague(row) {
    var select = row.querySelector("select[data-row-league]");
    if (select) return select.value;
    var box = row.querySelector("[data-grid-league]:checked");
    return box ? box.value : "";
  }

  // Only the roles of the assigned league stay usable; with no league, the general ones.
  function syncRoles(row) {
    var picked = pickedLeague(row);
    var usableCount = 0;
    row.querySelectorAll("[data-role-league]").forEach(function (box) {
      var belongs = box.dataset.roleLeague;
      var usable = picked ? belongs === picked : belongs === "";
      if (isGrid) {
        // Every column stays visible; a league role stays clickable because ticking it
        // assigns its league. Only general roles lock while a league is assigned.
        box.disabled = belongs === "" && picked !== "";
      } else {
        var holder = box.closest("label");
        (holder || box).hidden = !usable;
      }
      if (usable) usableCount += 1;
      else box.checked = false;
    });
    // hidden sits on the labels, so count the usable boxes rather than query for it.
    var empty = row.querySelector("[data-no-roles]");
    if (empty) empty.hidden = usableCount > 0;
    summarise(row);
  }

  // Grid: at most one league per row, so ticking one clears the others.
  function pickGridLeague(row, leagueId) {
    row.querySelectorAll("[data-grid-league]").forEach(function (box) {
      box.checked = box.value === leagueId;
    });
  }

  // The picker button shows the ticked roles on one line; CSS truncates the overflow.
  function summarise(row) {
    var summary = row.querySelector("[data-role-summary]");
    if (!summary) return;
    var names = [];
    row.querySelectorAll("[data-role-league]:checked").forEach(function (box) {
      var label = box.closest("label");
      names.push(label ? label.innerText.trim() : box.value);
    });
    summary.textContent = names.length ? names.join(", ") : "—";
    var toggle = summary.closest("button");
    if (toggle) toggle.title = names.join(", ");
  }

  function save(row) {
    var body = new FormData();
    body.append("row", row.dataset.volunteerRow);
    body.append("row_league_" + row.dataset.volunteerRow, pickedLeague(row));
    row.querySelectorAll("[data-role-league]:checked").forEach(function (box) {
      body.append("row_roles_" + row.dataset.volunteerRow, box.value);
    });

    row.classList.add("row-saving");
    fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf ? csrf.content : "", "X-Requested-With": "fetch" },
    })
      .then(function (response) {
        return response.json().then(function (data) {
          if (!response.ok || !data.ok) throw new Error(data.message || "Save failed.");
          return data;
        });
      })
      .then(function (data) {
        note(data.message, "success");
        // The counts belong to the whole tournament, so they move with every save.
        var stats = document.querySelector("[data-volunteer-stats]");
        if (stats && data.stats) stats.innerHTML = data.stats;
      })
      .catch(function (error) {
        note(error.message + " Reload the page and try again.", "error");
      })
      .finally(function () {
        row.classList.remove("row-saving");
      });
  }

  table.addEventListener("change", function (event) {
    var target = event.target;
    var row = rowOf(target);
    if (!row || !row.dataset.volunteerRow) return;
    if (target.matches("[data-row-league]")) {
      syncRoles(row);
      save(row);
    } else if (target.matches("[data-grid-league]")) {
      pickGridLeague(row, target.checked ? target.value : "");
      syncRoles(row);
      save(row);
    } else if (target.matches("[data-role-league]")) {
      var belongs = target.dataset.roleLeague;
      if (isGrid && target.checked && belongs && belongs !== pickedLeague(row)) {
        pickGridLeague(row, belongs);
        syncRoles(row);
      } else {
        summarise(row);
      }
      save(row);
    }
  });

  table.querySelectorAll("tr[data-volunteer-row]").forEach(syncRoles);

  // The manual button is the no-JS fallback; autosave makes it noise.
  var fallback = document.querySelector("[data-table-save-fallback]");
  if (fallback) fallback.hidden = true;
})();
