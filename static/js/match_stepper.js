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

  // The browser's clock goes along with a saved result (ISO-8601, UTC) so staff can spot a
  // double press; the server ignores a missing or odd value.
  document.addEventListener("submit", function (event) {
    var input = event.target.querySelector && event.target.querySelector("[data-device-time]");
    // The conflict page keeps the clock of the first press (data-device-time-keep) when it has one.
    if (input && !(input.hasAttribute("data-device-time-keep") && input.value)) {
      input.value = new Date().toISOString();
    }
  });

  function init() {
    // Delegated, so steppers inserted later (the Ctrl+K match popup) work too. Several
    // pages and the base template can load this file; the first copy wires the page.
    if (!document.documentElement.dataset.stepperWired) {
      document.documentElement.dataset.stepperWired = "1";
      document.addEventListener("click", function (event) {
        var btn = event.target.closest && event.target.closest(".js-stepper-dec, .js-stepper-inc");
        if (btn) adjustStepper(btn, btn.classList.contains("js-stepper-dec") ? -1 : 1);
      });
    }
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
