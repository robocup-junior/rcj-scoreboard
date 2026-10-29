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
    var a = selected._select;
    var b = chip._select;
    var first = a.value;
    a.value = b.value;
    b.value = first;
    var names = label(a) + " and " + label(b);
    refresh(selected);
    refresh(chip);
    clear();
    announce("Swapped " + names + ". Generate to confirm, or Update preview to re-check warnings.");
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

  function resubmit() {
    if (update && update.form) update.form.requestSubmit(update);
  }
  document.querySelectorAll('#fixture-roster input[name="bench"], #bring-select').forEach(
    function (control) {
      control.addEventListener("change", resubmit);
    }
  );
})();
