// Fixture preview (#375): tap a team, then tap another (or drag one onto the other), to
// swap them between pairings. A row's ⇄ button turns its pair around.
// A seat is submitted once per name. In a round robin a seat sits on every row its team plays,
// so a swap sets all selects of both seats: the page then shows what Generate saves. Turning
// one pair alone cannot be submitted there, so those rows get no ⇄ button.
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
  // Swiss with an odd team count: the sentence above the pairings names the team in the bye row.
  var byeName = document.querySelector("[data-bye-recipient]");
  var selected = null;
  var dragged = null;
  var chips = [];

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

  function seat(name, value) {
    chips.forEach(function (chip) {
      if (chip._select.name !== name) return;
      chip._select.value = value;
      refresh(chip);
      if (byeName && name === "seat-bye") byeName.textContent = label(chip._select);
    });
  }

  function swap(chipA, chipB) {
    var a = chipA._select;
    var b = chipB._select;
    if (a.name === b.name) {
      clear();
      announce("That is the same team. Selection cleared.");
      return;
    }
    var first = a.value;
    seat(a.name, b.value);
    seat(b.name, first);
    moveHandMarks(chipA, chipB);
    var names = label(a) + " and " + label(b);
    clear();
    announce("Swapped " + names + ". Generate to confirm, or Update preview to re-check warnings.");
  }

  // "set by hand" marks a team the organizers put into this match before the round was
  // paired. Turning the pair around takes the mark along; a swap with another match ends it.
  function moveHandMarks(chipA, chipB) {
    var a = chipA.parentNode.querySelector("[data-by-hand]");
    var b = chipB.parentNode.querySelector("[data-by-hand]");
    if (a && b && chipA.closest("tr") === chipB.closest("tr")) {
      var hidden = a.hidden;
      a.hidden = b.hidden;
      b.hidden = hidden;
      return;
    }
    if (a) a.hidden = true;
    if (b) b.hidden = true;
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

  function seatRows(chip) {
    return chips.filter(function (other) {
      return other._select.name === chip._select.name;
    }).length;
  }

  function addTurnButton(row) {
    var chips = row.querySelectorAll(".seat-chip");
    if (chips.length !== 2 || seatRows(chips[0]) > 1 || seatRows(chips[1]) > 1) return false;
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
    return true;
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
    chips.push(chip);
  });
  var turns = Array.prototype.filter.call(root.querySelectorAll("tbody tr"), addTurnButton);
  var turnHelp = root.querySelector("[data-turn-help]");
  if (turnHelp && !turns.length) turnHelp.hidden = true;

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
