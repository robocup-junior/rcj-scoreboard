// Field form (templates/field/form.html).
// 1. While "Any league" is chosen the league checkboxes are greyed out. Without this
//    script the server ignores any boxes left ticked under "Any league" and stores an
//    empty set.
// 2. On a new field, choosing a field type ticks the leagues set to that type (their
//    checkboxes carry data-table-type) and switches to "Only the leagues ticked below".
//    An edit never changes the host's ticks.
// 3. "Reset to the type's leagues" (new field and edit): sets the ticks to the leagues of the
//    chosen type at once, with no confirmation (LF-05). It says which leagues that is.
(function () {
  "use strict";

  document.querySelectorAll("[data-field-leagues]").forEach(function (group) {
    var radios = group.querySelectorAll('input[name="scope"]');
    var boxes = group.querySelectorAll('[data-field-leagues-list] input[type="checkbox"][name="leagues"]');

    function sync() {
      var any = group.querySelector('input[name="scope"][value="any"]:checked') !== null;
      boxes.forEach(function (box) {
        box.disabled = any;
      });
    }

    radios.forEach(function (radio) {
      radio.addEventListener("change", sync);
    });
    sync();

    var form = group.closest("form");
    var reset = group.querySelector("[data-reset-to-type]");
    if (form && reset) {
      var typeRadios = form.querySelectorAll('input[name="table_type"]');
      var chosenType = function () {
        var on = form.querySelector('input[name="table_type"]:checked');
        return on ? on.value : "";
      };
      var typeBoxes = function () {
        var type = chosenType();
        // "Other" is a non-matching catch-all: it has no leagues of its own.
        return Array.prototype.filter.call(boxes, function (box) {
          return type && type !== "other" && box.dataset.tableType === type;
        });
      };
      var names = function () {
        return typeBoxes().map(function (box) {
          var label = box.labels && box.labels[0];
          return label ? label.textContent.trim() : box.value;
        });
      };
      var relabel = function () {
        var list = names();
        reset.textContent = "Reset to the type's leagues: " + (list.length ? list.join(", ") : "any league");
      };
      reset.hidden = false;
      relabel();
      typeRadios.forEach(function (radio) { radio.addEventListener("change", relabel); });
      reset.addEventListener("click", function () {
        var wanted = typeBoxes();
        boxes.forEach(function (box) {
          box.checked = wanted.indexOf(box) >= 0;
          delete box.dataset.autoTicked;
        });
        var scope = group.querySelector('input[name="scope"][value="' + (wanted.length ? "listed" : "any") + '"]');
        if (scope) scope.checked = true;
        sync();
        group.querySelectorAll("details").forEach(function (d) {
          if (d.querySelector("input:checked")) d.open = true;
        });
        boxes.forEach(function (box) { box.dispatchEvent(new Event("change", { bubbles: true })); });
      });
    }
    if (!form || !group.hasAttribute("data-create")) return;
    form.querySelectorAll('input[name="table_type"]').forEach(function (radio) {
      radio.addEventListener("change", function () {
        var ticked = false;
        boxes.forEach(function (box) {
          // "Other" is a non-matching catch-all: it ticks nothing.
          var match = radio.value !== "other" && box.dataset.tableType === radio.value;
          // Untick only what an earlier type choice ticked, never the host's own ticks.
          if (match) {
            box.checked = true;
            box.dataset.autoTicked = "1";
            ticked = true;
          } else if (box.dataset.autoTicked) {
            box.checked = false;
            delete box.dataset.autoTicked;
          }
        });
        if (ticked) {
          var listed = group.querySelector('input[name="scope"][value="listed"]');
          if (listed) listed.checked = true;
          sync();
          // A box in the "Other leagues" disclosure must be visible once ticked.
          group.querySelectorAll("details").forEach(function (d) {
            if (d.querySelector("input:checked")) d.open = true;
          });
        }
      });
    });
  });
})();
