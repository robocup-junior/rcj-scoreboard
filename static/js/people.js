// Everyone (table and grid): autosave a row as soon as its league type or roles change.
// The table's role picker shows general roles, the roles of the row's league type, and
// anything already ticked (built-in roles carry their sport as their type); the grid shows
// every role to everyone. Unticking a reviewer role that drops submitted reviews asks first
// (data-drop-warning). A save the server refuses having changed nothing (data.revert) puts the
// row back as it was last saved. Without JS both post through the "Save" fallback button. The filter
// bar swaps the table in place (tab_swap.js), so listeners hang on the document and the rows
// are set up again after a swap.
(function () {
  "use strict";

  var TABLE = "[data-volunteer-table]";

  // The row's league type ("" when not set: then every role is offered): the pick of its
  // [data-row-type] pick list, or the hidden copy a committee's read-only row carries.
  function rowType(row) {
    var box = row.querySelector('[data-row-type] input[type="radio"]:checked, input[type="hidden"][name^="row_type_"]');
    return box ? box.value : "";
  }

  function syncRoles(row) {
    if (!row.closest("[data-volunteer-grid]")) {
      var type = rowType(row);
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

  // Staff roles are the tokens that are not a custom role's numeric pk, and the referee role
  // (taking it away deletes the referee record, so it is guarded like a staff role).
  function isStaff(box) {
    return !/^\d+$/.test(box.value) || box.hasAttribute("data-shown-role");
  }

  // The staff roles the server last confirmed this row shows. A save only changes staff
  // roles against these, so a page left open never revokes a role granted elsewhere.
  function shownStaff(row) {
    return Array.prototype.map.call(row.querySelectorAll("input[data-shown-staff]"), function (input) {
      return input.value;
    });
  }

  function setShownStaff(row, keys) {
    var pk = row.dataset.volunteerRow;
    var anchor = row.querySelector('input[type="hidden"][name="row"]');
    row.querySelectorAll("input[data-shown-staff]").forEach(function (input) { input.remove(); });
    keys.forEach(function (key) {
      anchor.after(rcj.el("input", { type: "hidden", name: "shown_" + pk, value: key, "data-shown-staff": true }));
    });
  }

  function whyNot(answer) {
    if (!answer.status) return "Save failed (network error). Reload the page.";
    if (!Object.keys(answer.body).length) return "Save failed (HTTP " + answer.status + "). Reload the page.";
    // A refusal that changed nothing puts the row back (body.revert): no reload needed.
    return (answer.message || "Save failed.") + (answer.body.revert ? "" : " Reload the page and try again.");
  }

  // One save in flight per row. Changes made meanwhile collapse into one follow-up save of
  // the row's latest state, so saves reach the server in order and none overwrites a newer one.
  var inFlight = {};
  var queued = {};
  // Each row's league type and ticked roles as the server last saved them (or the page showed).
  var saved = {};

  function rowState(row) {
    return {
      type: rowType(row),
      roles: Array.prototype.map.call(row.querySelectorAll("[data-role-type]:checked"), function (box) {
        return box.value;
      }),
    };
  }

  function restore(row) {
    var state = saved[row.dataset.volunteerRow];
    if (!state) return;
    row.querySelectorAll('[data-row-type] input[type="radio"]').forEach(function (radio) {
      radio.checked = radio.value === state.type;
    });
    row.querySelectorAll("[data-role-type]").forEach(function (box) {
      box.checked = state.roles.indexOf(box.value) !== -1;
    });
    syncRoles(row);
  }

  function save(row) {
    var pk = row.dataset.volunteerRow;
    if (inFlight[pk]) {
      queued[pk] = true;
      return;
    }
    inFlight[pk] = true;

    var body = new FormData();
    body.append("row", pk);
    body.append("row_type_" + pk, rowType(row));
    var sentStaff = [];
    var sent = rowState(row);
    row.querySelectorAll("[data-role-type]:checked").forEach(function (box) {
      body.append("row_roles_" + pk, box.value);
      if (isStaff(box)) sentStaff.push(box.value);
    });
    shownStaff(row).forEach(function (key) { body.append("shown_" + pk, key); });

    row.classList.add("row-saving");
    rcj.api.post(row.closest(TABLE).dataset.volunteerTable, body).then(function (answer) {
      if (answer.ok) {
        setShownStaff(row, sentStaff);
        saved[pk] = sent;
        rcj.toast(answer.message, { level: "success" });
        // The counts belong to the whole tournament, so they move with every save.
        var stats = document.querySelector("[data-volunteer-stats]");
        if (stats && answer.body.stats) stats.innerHTML = answer.body.stats;
      } else {
        if (answer.body.revert) {
          delete queued[pk]; // the row goes back to what is saved: nothing is left to send
          restore(row);
        }
        rcj.toast(whyNot(answer), { level: "error" });
      }
      delete inFlight[pk];
      if (queued[pk]) {
        delete queued[pk];
        save(row);
      } else {
        row.classList.remove("row-saving");
      }
    });
  }

  document.addEventListener("change", function (event) {
    var target = event.target;
    var row = target.closest(TABLE + " tr[data-volunteer-row]");
    if (!row) return;
    if (target.type === "radio" && target.closest("[data-row-type]")) {
      syncRoles(row);
      save(row);
    } else if (target.matches("[data-role-type]")) {
      var warning = target.getAttribute("data-drop-warning");
      if (warning && !target.checked) {
        // Taking a reviewer role drops the reviews they submitted: say so before saving.
        target.checked = true;
        rcj.dialog.confirm({
          body: warning + ". Remove the role anyway?", action: "Remove the role", danger: true, anchor: target,
        }).then(function (yes) {
          if (!yes) return;
          target.checked = false;
          target.removeAttribute("data-drop-warning");
          summarise(row);
          save(row);
        });
        return;
      }
      summarise(row);
      save(row);
    }
  });

  rcj.onContent(function () {
    document.querySelectorAll(TABLE + " tr[data-volunteer-row]").forEach(function (row) {
      saved[row.dataset.volunteerRow] = rowState(row);
      syncRoles(row);
    });
    // The manual button is the no-JS fallback; autosave makes it noise.
    var fallback = document.querySelector("[data-table-save-fallback]");
    if (fallback) fallback.hidden = true;
  });
})();
