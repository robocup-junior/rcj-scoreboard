/**
 * Match result entry form enhancers (#27).
 *
 * - `.match-stepper` with `.js-stepper-dec` / `.js-stepper-inc`
 *   buttons and a sibling `.match-stepper-input` number input: the
 *   buttons increment / decrement the input, clamp at 0, dispatch a
 *   `change` event.
 * - `.match-edit-forfeit[data-depends-on][data-show-when]`: shown
 *   only when the referenced select equals the `data-show-when`
 *   value.
 *
 * Both enhancements are progressive — the form remains fully usable
 * without this script.
 */
(function () {
  function adjustStepper(button, delta) {
    var container = button.closest(".match-stepper");
    if (!container) return;
    var input = container.querySelector(".match-stepper-input");
    if (!input) return;
    var current = parseInt(input.value, 10);
    if (isNaN(current)) current = 0;
    var next = current + delta;
    if (next < 0) next = 0;
    input.value = next;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function syncForfeitVisibility(container, select) {
    var expected = container.dataset.showWhen;
    container.style.display = select.value === expected ? "" : "none";
  }

  function init() {
    document.querySelectorAll(".js-stepper-dec").forEach(function (btn) {
      btn.addEventListener("click", function () {
        adjustStepper(btn, -1);
      });
    });
    document.querySelectorAll(".js-stepper-inc").forEach(function (btn) {
      btn.addEventListener("click", function () {
        adjustStepper(btn, +1);
      });
    });
    document.querySelectorAll(".match-edit-forfeit").forEach(function (container) {
      var select = document.getElementById(container.dataset.dependsOn);
      if (!select) return;
      syncForfeitVisibility(container, select);
      select.addEventListener("change", function () {
        syncForfeitVisibility(container, select);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
