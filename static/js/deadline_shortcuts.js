// The deadline shortcut buttons (documents/_deadline_buttons.html), on the Documents hub and in
// the document editor: one delegated handler fills the date and time (a datetime-local input, or
// a date and a time input) and the zone picker the button names, and tells their listeners.
(function () {
  "use strict";
  if (window.rcjDeadlineShortcuts) return;
  window.rcjDeadlineShortcuts = true;

  function fill(id, value) {
    var field = id && document.getElementById(id);
    if (!field) return;
    if (field.matches("[data-picklist]")) {
      // The zone is a single pick list: pick its row (set() tells the list's listeners).
      if (field.picklist) field.picklist.set([value]);
      else field.querySelectorAll('input[type="radio"]').forEach(function (b) { b.checked = b.value === value; });
      return;
    }
    field.value = value;
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-deadline-shortcut]");
    if (!button) return;
    var data = button.dataset;
    var parts = data.value.split("T");
    fill(data.zoneId, data.zone);
    if (data.inputId) {
      fill(data.inputId, data.value);
    } else {
      fill(data.dateId, parts[0]);
      fill(data.timeId, parts[1]);
    }
  });
})();
