// Fixture preview (#375): tap a team, then tap another, to swap them between pairings.
// The seat <select>s stay the source of truth (they are what the forms submit), so the
// page works without this script; here each select is hidden behind a button. Changing the
// bench or bring-in lists changes the structure, so those re-render the preview from the
// server ("Update preview" is a GET).
(function () {
  "use strict";

  var root = document.querySelector("[data-fixture-preview]");
  if (!root) return;
  var status = document.getElementById("fixture-preview-status");
  var update = document.getElementById("update-preview");
  var selected = null;

  function announce(text) {
    if (status) status.textContent = text;
  }

  function label(select) {
    var option = select.options[select.selectedIndex];
    return option ? option.text : "";
  }

  function refresh(chip) {
    chip.textContent = label(chip._select);
  }

  function clear() {
    if (selected) {
      selected.setAttribute("aria-pressed", "false");
      selected.classList.remove("is-selected");
    }
    selected = null;
  }

  function onTap(chip) {
    if (selected === chip) {
      clear();
      announce(gettext("Selection cleared."));
      return;
    }
    if (!selected) {
      selected = chip;
      chip.setAttribute("aria-pressed", "true");
      chip.classList.add("is-selected");
      announce(interpolate(
        gettext("%(team)s selected. Choose the team to swap with."), { team: label(chip._select) }, true));
      return;
    }
    var a = selected._select;
    var b = chip._select;
    var first = a.value;
    a.value = b.value;
    b.value = first;
    var names = { first: label(a), second: label(b) };
    refresh(selected);
    refresh(chip);
    clear();
    announce(interpolate(
      gettext("Swapped %(first)s and %(second)s. Generate to confirm, or Update preview to re-check warnings."),
      names, true));
  }

  root.querySelectorAll("select.seat-select").forEach(function (select) {
    var chip = document.createElement("button");
    chip.type = "button";
    chip.className = "btn btn-sm seat-chip";
    chip.setAttribute("aria-pressed", "false");
    chip.setAttribute("aria-label", select.getAttribute("aria-label") + ": " + label(select));
    chip._select = select;
    refresh(chip);
    chip.addEventListener("click", function () {
      onTap(chip);
    });
    select.hidden = true;
    select.parentNode.insertBefore(chip, select);
  });

  // Changing the bench or the bring-in list reloads the preview from the server. Keep the
  // reader where they were: remember the scroll position and the control that had focus, and
  // put both back on the new page.
  var KEY = "fixture-preview-position";
  function controlKey(control) {
    return control && control.name ? control.name + "=" + control.value : "";
  }
  function restore() {
    var saved = null;
    try {
      saved = JSON.parse(window.sessionStorage.getItem(KEY) || "null");
      window.sessionStorage.removeItem(KEY);
    } catch (e) {
      return;
    }
    if (!saved || saved.path !== window.location.pathname) return;
    window.scrollTo(0, saved.y || 0);
    var match = Array.prototype.find.call(
      document.querySelectorAll('#fixture-roster input[name="bench"], #bring-select input[name="bring"]'),
      function (control) {
        return controlKey(control) === saved.key;
      }
    );
    if (match) match.focus({ preventScroll: true });
    announce(gettext("Preview updated."));
  }
  function resubmit(control) {
    try {
      window.sessionStorage.setItem(
        KEY,
        JSON.stringify({
          path: window.location.pathname,
          y: window.scrollY,
          key: controlKey(control),
        })
      );
    } catch (e) {
      /* storage can be blocked: the preview still reloads */
    }
    announce(gettext("Updating the preview."));
    if (update && update.form) update.form.requestSubmit(update);
  }
  restore();
  document.querySelectorAll('#fixture-roster input[name="bench"], #bring-select input[name="bring"]').forEach(
    function (control) {
      control.addEventListener("change", function () {
        resubmit(control);
      });
    }
  );
})();
