// Volunteer form: the order roles are ticked in is the preference ranking. Each ticked
// box shows its rank, and the hidden role_order field carries the order to the server.
// Without JS the field keeps its rendered value and the server ranks any newly ticked
// role after it, in page order.
(function () {
  "use strict";

  var holder = document.querySelector("[data-role-ranking]");
  var orderField = document.getElementById("id_role_order");
  if (!holder || !orderField) return;
  var boxes = holder.querySelectorAll('input[type="checkbox"][name="role_preferences"]');

  var order = orderField.value.split(",").filter(function (pk) {
    return holder.querySelector('input[name="role_preferences"][value="' + pk + '"]:checked');
  });
  // Ticked on render but missing from the order (a re-rendered invalid form): page order.
  boxes.forEach(function (box) {
    if (box.checked && order.indexOf(box.value) === -1) order.push(box.value);
  });

  function render() {
    orderField.value = order.join(",");
    boxes.forEach(function (box) {
      var badge = box.closest("label").querySelector("[data-pref-rank]");
      var rank = order.indexOf(box.value) + 1;
      badge.textContent = rank ? String(rank) : "";
      badge.hidden = !rank;
    });
  }

  holder.addEventListener("change", function (event) {
    var box = event.target;
    if (box.name !== "role_preferences") return;
    var at = order.indexOf(box.value);
    if (box.checked && at === -1) order.push(box.value);
    if (!box.checked && at !== -1) order.splice(at, 1);
    render();
  });
  render();
})();

// Volunteer table and grid: autosave a row as soon as its league type or roles change.
// The table's role picker shows general roles, the roles of the row's league type, and
// anything already ticked; the grid shows every role to everyone. Without JS both post
// through the "Save table" fallback button.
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

  // The host's pick, else what the first preferred role implies ("" when nothing does).
  function effectiveType(row) {
    var select = row.querySelector("select[data-row-type]");
    if (!select) return "";
    return select.value || select.dataset.autoType || "";
  }

  function syncRoles(row) {
    if (!isGrid) {
      var type = effectiveType(row);
      row.querySelectorAll("[data-role-type]").forEach(function (box) {
        var roleType = box.dataset.roleType;
        var usable = !roleType || !type || roleType === type || box.checked;
        (box.closest("label") || box).hidden = !usable;
      });
    }
    summarise(row);
  }

  // The picker button shows the ticked roles on one line; CSS truncates the overflow.
  function summarise(row) {
    var summary = row.querySelector("[data-role-summary]");
    if (!summary) return;
    var names = [];
    row.querySelectorAll("[data-role-type]:checked").forEach(function (box) {
      var label = box.closest("label");
      names.push(label ? label.innerText.trim() : box.value);
    });
    summary.textContent = names.length ? names.join(", ") : "—";
    var toggle = summary.closest("button");
    if (toggle) toggle.title = names.join(", ");
  }

  function save(row) {
    var pk = row.dataset.volunteerRow;
    var body = new FormData();
    body.append("row", pk);
    var select = row.querySelector("select[data-row-type]");
    body.append("row_type_" + pk, select ? select.value : "");
    row.querySelectorAll("[data-role-type]:checked").forEach(function (box) {
      body.append("row_roles_" + pk, box.value);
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
    var row = target.closest("tr");
    if (!row || !row.dataset.volunteerRow) return;
    if (target.matches("[data-row-type]")) {
      syncRoles(row);
      save(row);
    } else if (target.matches("[data-role-type]")) {
      summarise(row);
      save(row);
    }
  });

  table.querySelectorAll("tr[data-volunteer-row]").forEach(syncRoles);

  // The manual button is the no-JS fallback; autosave makes it noise.
  var fallback = document.querySelector("[data-table-save-fallback]");
  if (fallback) fallback.hidden = true;
})();
