// Arrival and departure (people/_travel_times.html): "I don't know yet" closes its date. Without
// JS a date given wins over the tick.
(function () {
  "use strict";

  document.querySelectorAll("[data-travel-times]").forEach(function (group) {
    ["arrival", "departure"].forEach(function (name) {
      var at = group.querySelector('[name$="' + name + '_at"]');
      var unknown = group.querySelector('[name$="' + name + '_unknown"]');
      function render() {
        at.disabled = unknown.checked;
        at.required = !unknown.checked;
      }
      unknown.addEventListener("change", render);
      render();
    });
  });
})();
