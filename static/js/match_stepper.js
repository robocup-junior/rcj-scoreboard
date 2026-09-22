// Match edit form enhancers: .match-stepper +/- buttons clamp the sibling
// .match-stepper-input at 0 and fire `change`; .match-edit-forfeit blocks
// show only while the select named by data-depends-on equals data-show-when.
(function () {
  function adjustStepper(button, delta) {
    var container = button.closest(".match-stepper");
    var input = container && container.querySelector(".match-stepper-input");
    if (!input) return;
    var current = parseInt(input.value, 10) || 0;
    input.value = Math.max(0, current + delta);
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function init() {
    [[".js-stepper-dec", -1], [".js-stepper-inc", 1]].forEach(function (pair) {
      document.querySelectorAll(pair[0]).forEach(function (btn) {
        btn.addEventListener("click", function () { adjustStepper(btn, pair[1]); });
      });
    });
    document.querySelectorAll(".match-edit-forfeit").forEach(function (container) {
      var select = document.getElementById(container.dataset.dependsOn);
      if (!select) return;
      function sync() {
        container.style.display = select.value === container.dataset.showWhen ? "" : "none";
      }
      sync();
      select.addEventListener("change", sync);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
