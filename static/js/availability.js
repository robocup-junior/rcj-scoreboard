// The days someone can help (people/_availability_times.html): a tick per day; a ticked day shows
// "Whole day" / "From-to"; only From-to shows the two times. The times of a day that is not
// From-to are disabled, so they are not posted (the server reads an empty pair as the whole day).
// Without this file every row shows its tick and both times, with a hint.
(function () {
  "use strict";

  document.querySelectorAll("[data-availability]").forEach(function (root) {
    root.classList.add("is-enhanced");
    root.querySelectorAll("[data-avail-day]").forEach(function (row) {
      var tick = row.querySelector('input[type="checkbox"]');
      var span = row.querySelector("[data-avail-span]");
      var whole = row.querySelector("[data-avail-whole]");
      var fromTo = row.querySelector("[data-avail-from-to]");
      var box = row.querySelector("[data-avail-times-box]");
      var inputs = box.querySelectorAll("input");
      var group = "avail-mode-" + tick.value; // never posted: the radios are for the script only
      whole.name = fromTo.name = group;
      // A day that already has times (or a time error) starts on From-to.
      var withTimes = Array.prototype.some.call(inputs, function (input) {
        return input.value || input.getAttribute("aria-invalid") === "true";
      });
      fromTo.checked = withTimes;
      whole.checked = !withTimes;

      function update(focusFrom) {
        var show = tick.checked && fromTo.checked;
        span.hidden = !tick.checked;
        box.hidden = !show;
        inputs.forEach(function (input) { input.disabled = !show; });
        if (show && focusFrom) inputs[0].focus();
      }

      tick.addEventListener("change", function () { update(false); });
      whole.addEventListener("change", function () { update(false); });
      fromTo.addEventListener("change", function () { update(true); });
      update(false);
    });
  });
})();
