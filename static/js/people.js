// Everyone (table and grid): autosave a row as soon as its league type or roles change.
// The table's role picker shows general roles, the roles of the row's league type, and
// anything already ticked (built-in roles carry their sport as their type); a row arrives with
// the boxes of the roles held and gets the others when its picker first opens. The grid shows
// every role to everyone. Unticking a reviewer role that drops submitted reviews asks first
// (data-drop-warning). A save the server refuses having changed nothing (data.revert) puts the
// row back as it was last saved. Without JS both post through the "Save" fallback button. The filter
// bar swaps the table in place (tab_swap.js), so listeners hang on the document and the rows
// are set up again on `content:swapped`.
(function () {
  "use strict";

  var TABLE = "[data-volunteer-table]";
  var csrf = document.querySelector('meta[name="csrf-token"]');

  function note(message, level) {
    if (window.rcjToast) window.rcjToast(message, { level: level });
  }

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

  // Put a copy of every role the page offers ([data-role-choices]) into the row's picker, in the
  // page's order; the boxes of the roles held, which the row came with, stay as they are.
  function fillPicker(menu) {
    var row = menu.closest("tr[data-volunteer-row]");
    var choices = document.querySelector("template[data-role-choices]");
    if (!row || !choices || menu.hasAttribute("data-filled")) return;
    menu.setAttribute("data-filled", "");
    var own = {};
    menu.querySelectorAll("[data-role-type]").forEach(function (box) {
      own[box.value] = box.closest("label");
    });
    choices.content.querySelectorAll("label").forEach(function (choice) {
      var label = own[choice.querySelector("input").value];
      if (!label) {
        label = document.importNode(choice, true);
        label.querySelector("input").name = "row_roles_" + row.dataset.volunteerRow;
      }
      menu.append(label);
    });
    syncRoles(row);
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
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = "shown_" + pk;
      input.value = key;
      input.setAttribute("data-shown-staff", "");
      anchor.after(input);
    });
  }

  function readJson(response) {
    var type = response.headers.get("content-type") || "";
    if (type.indexOf("application/json") === -1) {
      throw new Error(interpolate(gettext("Save failed (HTTP %(status)s). Reload the page."), { status: response.status }, true));
    }
    return response.json().then(function (data) {
      if (!response.ok || !data.ok) {
        // A refusal that changed nothing puts the row back (data.revert): no reload needed.
        var text = data.message || gettext("Save failed.");
        var error = new Error(data.revert ? text : text + " " + gettext("Reload the page and try again."));
        error.revert = !!data.revert;
        throw error;
      }
      return data;
    });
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
    fetch(row.closest(TABLE).dataset.volunteerTable, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf ? csrf.content : "", "X-Requested-With": "fetch" },
    })
      .then(readJson)
      .then(function (data) {
        setShownStaff(row, sentStaff);
        saved[pk] = sent;
        note(data.message, "success");
        // The counts belong to the whole tournament, so they move with every save.
        var stats = document.querySelector("[data-volunteer-stats]");
        if (stats && data.stats) stats.innerHTML = data.stats;
      })
      .catch(function (error) {
        var network = error instanceof TypeError;
        if (error.revert) {
          delete queued[pk]; // the row goes back to what is saved: nothing is left to send
          restore(row);
        }
        note(network ? gettext("Save failed (network error). Reload the page.") : error.message, "error");
      })
      .finally(function () {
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
      if (warning && !target.checked && window.rcjConfirm) {
        // Taking a reviewer role drops the reviews they submitted: say so before saving.
        target.checked = true;
        window.rcjConfirm(
          interpolate(gettext("%(warning)s. Remove the role anyway?"), { warning: warning }, true),
          function () {
            target.checked = false;
            target.removeAttribute("data-drop-warning");
            summarise(row);
            save(row);
          },
          gettext("Remove the role"),
          { danger: true, anchor: target }
        );
        return;
      }
      summarise(row);
      save(row);
    }
  });

  document.addEventListener("show.bs.dropdown", function (event) {
    var menu = event.target.parentElement.querySelector("[data-role-menu]");
    if (menu) fillPicker(menu);
  });

  function init() {
    document.querySelectorAll(TABLE + " tr[data-volunteer-row]").forEach(function (row) {
      saved[row.dataset.volunteerRow] = rowState(row);
      syncRoles(row);
    });
    // The manual button is the no-JS fallback; autosave makes it noise.
    var fallback = document.querySelector("[data-table-save-fallback]");
    if (fallback) fallback.hidden = true;
  }

  init();
  document.addEventListener("content:swapped", init); // the filter bar swapped the table in
})();
