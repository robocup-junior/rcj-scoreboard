// Users & roles, advanced view: save a person's roles as soon as one of their boxes
// changes. Each row is a form (`people-<pk>`; the checkboxes join it through `form=`), and
// the server answers a fetch POST with {ok, message, gone}. Saves run one at a time per
// row: a change made during a save is sent when that save settles, so the server ends up
// with what the row shows. A refused save puts the row back to its last saved state.
// Without JS each row's Save button posts the same form.
(function () {
  "use strict";

  var table = document.querySelector("[data-staff-people]");
  if (!table) return;

  var rows = new Map(); // form -> {saved: [checked…], busy, pending}

  function note(message, level) {
    if (message && window.rcjToast) window.rcjToast(message, { level: level });
  }

  function boxes(form) {
    return Array.prototype.filter.call(form.elements, function (el) {
      return el.type === "checkbox";
    });
  }

  function snapshot(form) {
    return boxes(form).map(function (box) {
      return box.checked;
    });
  }

  function restore(form, checked) {
    boxes(form).forEach(function (box, i) {
      box.checked = checked[i];
    });
  }

  function save(form) {
    var state = rows.get(form);
    if (state.busy) {
      state.pending = true;
      return;
    }
    state.busy = true;
    var sent = snapshot(form);
    var row = form.closest("tr");
    row.classList.add("row-saving");
    // The form carries the CSRF token and posts to this page. Not form.action: the form's
    // <input name="action"> shadows that property.
    fetch(window.location.href, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    })
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok || !data.ok) {
              throw new Error(data.message || "Save failed. Reload the page and try again.");
            }
            return data;
          });
      })
      .then(function (data) {
        state.saved = sent;
        note(data.message, "success");
        if (data.gone) {
          // No role left: the person drops out of this table, like after a reload.
          state.pending = false;
          rows.delete(form);
          row.remove();
        }
      })
      .catch(function (error) {
        state.pending = false;
        restore(form, state.saved);
        note(
          error instanceof TypeError ? "Save failed. Check the connection and try again." : error.message,
          "error"
        );
      })
      .finally(function () {
        state.busy = false;
        row.classList.remove("row-saving");
        if (state.pending) {
          state.pending = false;
          save(form);
        }
      });
  }

  table.querySelectorAll("tr[data-person-row] form").forEach(function (form) {
    rows.set(form, { saved: snapshot(form), busy: false, pending: false });
  });

  table.addEventListener("change", function (event) {
    var box = event.target;
    if (box.type !== "checkbox" || !rows.has(box.form)) return;
    var warning = box.getAttribute("data-drop-warning");
    if (warning && !box.checked && window.rcjConfirm) {
      // Revoking a reviewer role drops their submitted reviews: say so before saving.
      box.checked = true;
      window.rcjConfirm(
        warning + ". Remove the role anyway?",
        function () {
          box.checked = false;
          box.removeAttribute("data-drop-warning");
          save(box.form);
        },
        "Remove the role",
        { danger: true, anchor: box }
      );
      return;
    }
    save(box.form);
  });

  // The Save buttons are the no-JS fallback; autosave makes them noise.
  table.querySelectorAll("[data-autosave-fallback]").forEach(function (node) {
    node.hidden = true;
  });
  var hint = document.querySelector("[data-autosave-note]");
  if (hint) hint.hidden = false;
})();
