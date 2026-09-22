// Match edit form enhancers: .match-stepper +/- buttons clamp the sibling
// .match-stepper-input at 0 and fire `change`; .match-edit-forfeit blocks
// show only while the select named by data-depends-on equals data-show-when.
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
      btn.addEventListener("click", function () { adjustStepper(btn, -1); });
    });
    document.querySelectorAll(".js-stepper-inc").forEach(function (btn) {
      btn.addEventListener("click", function () { adjustStepper(btn, +1); });
    });
    document.querySelectorAll(".match-edit-forfeit").forEach(function (container) {
      var select = document.getElementById(container.dataset.dependsOn);
      if (!select) return;
      syncForfeitVisibility(container, select);
      select.addEventListener("change", function () { syncForfeitVisibility(container, select); });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
