// The Runs page's bulk bar: "Set status" asks once, in red, before it wipes judged results. Each
// ticked row says which statuses would wipe its result (data-wipes, from rescue.run_writes.
// plan_status); when the picked status is one of them for n ticked runs, the button carries the
// question for confirm_forms.js (data-confirm-button), else none.
(function () {
  "use strict";
  var form = document.getElementById("runs-bulk");
  var button = form && form.querySelector("[data-bulk-status-button]");
  if (!button) return;

  function picked() {
    var radio = form.querySelector('input[type="radio"][name="status"]:checked');
    return radio ? radio : null;
  }

  function update() {
    var radio = picked();
    var n = 0;
    if (radio) {
      document.querySelectorAll('input[type="checkbox"][name="run_id"]:checked').forEach(function (box) {
        if ((box.getAttribute("data-wipes") || "").split(" ").indexOf(radio.value) >= 0) n += 1;
      });
    }
    if (!n) {
      ["data-confirm-button", "data-confirm-label", "data-confirm-danger"].forEach(function (a) { button.removeAttribute(a); });
      return;
    }
    var label = (radio.closest("[data-pl-row]") || radio.parentElement).textContent.trim();
    button.setAttribute(
      "data-confirm-button",
      "Set to " + label + "? This clears the score, time and judge sheet of " + n + " run" + (n === 1 ? "" : "s") + ". It cannot be undone."
    );
    button.setAttribute("data-confirm-label", "Clear and set");
    button.setAttribute("data-confirm-danger", "");
  }

  form.addEventListener("change", update);
  form.addEventListener("bulk:change", update);
  document.addEventListener("picklist:change", update);
  update();
})();
