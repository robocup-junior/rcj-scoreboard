// Rescue Runs page (templates/rescue/run_overview.html):
// 1. Toggle the "time to change a field's map" block based on mode and selected fields/maps.
// 2. Warn before bulk status changes that would wipe judged run results.
(function () {
  "use strict";

  // Map-change duration field visibility in the schedule generator
  var block = document.querySelector("[data-map-change]");
  var genForm = block && block.closest("form");
  if (genForm) {
    var picked = function (name) {
      return genForm.querySelectorAll('input[name="' + name + '"]:checked').length;
    };
    var updateGen = function () {
      var fields = picked("fields_");
      var maps = picked("maps");
      var mode = genForm.querySelector('input[name="schedule_mode"]:checked');
      var changes = mode && mode.value === "fixedMap"
        ? maps > 1
        : !(fields >= maps && fields % maps === 0);
      block.hidden = !(fields > 0 && maps > 0 && changes);
    };
    genForm.addEventListener("picklist:change", updateGen);
    genForm.addEventListener("change", updateGen);
  }

  // Bulk status confirmation when selected runs already have results
  var bulkForm = document.getElementById("runs-bulk");
  var button = bulkForm && bulkForm.querySelector("[data-bulk-status-button]");
  if (button) {
    var updateBulk = function () {
      var radio = bulkForm.querySelector('input[type="radio"][name="status"]:checked');
      var n = 0;
      if (radio) {
        document.querySelectorAll('input[type="checkbox"][name="run_id"]:checked').forEach(function (box) {
          if ((box.getAttribute("data-wipes") || "").split(" ").indexOf(radio.value) >= 0) n += 1;
        });
      }
      if (!n) {
        ["data-confirm-button", "data-confirm-label", "data-confirm-danger"].forEach(function (a) {
          button.removeAttribute(a);
        });
        return;
      }
      var label = (radio.closest("[data-pl-row]") || radio.parentElement).textContent.trim();
      button.setAttribute(
        "data-confirm-button",
        "Set to " + label + "? This clears the score, time and judge sheet of " + n + " run" + (n === 1 ? "" : "s") + ". It cannot be undone."
      );
      button.setAttribute("data-confirm-label", "Clear and set");
      button.setAttribute("data-confirm-danger", "");
    };
    // On the form, not on `document`: a filter swap (tab_swap.js) replaces the form and runs this
    // script again, and a listener on `document` would keep every replaced form in memory.
    bulkForm.addEventListener("change", updateBulk);
    bulkForm.addEventListener("bulk:change", updateBulk);
    bulkForm.addEventListener("picklist:change", updateBulk);
    updateBulk();
  }
})();
