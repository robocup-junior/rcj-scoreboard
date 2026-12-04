// Match edit form enhancers: .match-stepper +/- buttons clamp the sibling
// .match-stepper-input at 0 and fire `change`; .match-edit-forfeit blocks
// show only while the pick list whose id is data-depends-on has data-show-when picked.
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
    // On the conflict page "Keep mine" uses my_device_submitted_at instead; this one is the save's own.
    if (input) {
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
      var list = document.getElementById(container.dataset.dependsOn);
      if (!list) return;
      function sync() {
        var picked = list.querySelector("input:checked");
        container.style.display = picked && picked.value === container.dataset.showWhen ? "" : "none";
      }
      sync();
      list.addEventListener("change", sync);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
