// Fixture preview (#375): tap a team, then tap another (or drag one onto the other), to
// swap them between pairings. A row's ⇄ button turns its pair around.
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
  var dragged = null;

  function announce(text) {
    if (status) status.textContent = text;
  }

  function label(select) {
    var option = select.options[select.selectedIndex];
    return option ? option.text : "";
  }

  function refresh(chip) {
    var select = chip._select;
    chip.textContent = label(select);
    chip.setAttribute("aria-label", select.getAttribute("aria-label") + ": " + label(select));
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
      announce("Selection cleared.");
      return;
    }
    if (!selected) {
      selected = chip;
      chip.setAttribute("aria-pressed", "true");
      chip.classList.add("is-selected");
      announce(label(chip._select) + " selected. Choose the team to swap with.");
      return;
    }
    swap(selected, chip);
  }

  function swap(chipA, chipB) {
    var a = chipA._select;
    var b = chipB._select;
    var first = a.value;
    a.value = b.value;
    b.value = first;
    var names = label(a) + " and " + label(b);
    refresh(chipA);
    refresh(chipB);
    clear();
    announce("Swapped " + names + ". Generate to confirm, or Update preview to re-check warnings.");
  }

  function addDrag(chip) {
    chip.draggable = true;
    chip.addEventListener("dragstart", function (event) {
      dragged = chip;
      event.dataTransfer.setData("text/plain", label(chip._select));
    });
    chip.addEventListener("dragover", function (event) {
      if (!dragged || dragged === chip) return;
      event.preventDefault();
      chip.classList.add("is-drop-target");
    });
    chip.addEventListener("dragleave", function () {
      chip.classList.remove("is-drop-target");
    });
    chip.addEventListener("drop", function (event) {
      event.preventDefault();
      chip.classList.remove("is-drop-target");
      if (dragged && dragged !== chip) swap(dragged, chip);
    });
    chip.addEventListener("dragend", function () {
      dragged = null;
      root.querySelectorAll(".seat-chip.is-drop-target").forEach(function (target) {
        target.classList.remove("is-drop-target");
      });
    });
  }

  function addTurnButton(row) {
    var chips = row.querySelectorAll(".seat-chip");
    if (chips.length !== 2) return;
    var code = row.cells[0].textContent.trim();
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm seat-turn";
    button.textContent = "⇄";
    button.title = "Swap home and away";
    button.setAttribute("aria-label", "Swap home and away of " + code);
    button.addEventListener("click", function () {
      swap(chips[0], chips[1]);
      announce(
        "Swapped home and away of " + code + ": " + label(chips[0]._select) +
          " is now home. Generate to confirm, or Update preview to re-check warnings."
      );
    });
    chips[1].parentNode.appendChild(button);
  }

  root.querySelectorAll("select.seat-select").forEach(function (select) {
    var chip = document.createElement("button");
    chip.type = "button";
    chip.className = "btn btn-sm seat-chip";
    chip.setAttribute("aria-pressed", "false");
    chip._select = select;
    refresh(chip);
    chip.addEventListener("click", function () {
      onTap(chip);
    });
    addDrag(chip);
    select.hidden = true;
    select.parentNode.insertBefore(chip, select);
  });
  root.querySelectorAll("tbody tr").forEach(addTurnButton);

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
    announce("Preview updated.");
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
    announce("Updating the preview.");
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
