// The Items tab of the materials area: rows save themselves when their select or date changes,
// the tick column counts for the deadline bar, and the bar's shortcuts fill its date, time and zone.
(function () {
  "use strict";

  document.querySelectorAll("form[data-doc-inline]").forEach(function (form) {
    form.addEventListener("change", function () { form.requestSubmit(); });
    form.querySelectorAll("[data-inline-fallback]").forEach(function (b) { b.hidden = true; });
  });

  var bar = document.getElementById("deadline-bar");
  if (!bar) { return; }
  var ticks = function () { return document.querySelectorAll('input[name="items"][form="deadline-bar"]'); };
  var button = bar.querySelector("[data-apply]");
  var count = function () {
    var n = 0;
    ticks().forEach(function (box) { if (box.checked) { n += 1; } });
    return n;
  };
  var refresh = function () {
    var n = count();
    button.textContent = "Set on the ticked rows (" + n + ")";
    button.disabled = n === 0;
  };
  // On the page's own root, so the listener goes with the page when tab_swap.js swaps it out.
  (bar.closest("[data-swap-root]") || document).addEventListener("change", function (event) {
    var t = event.target;
    if (t.matches('input[name="items"][form="deadline-bar"]')) { refresh(); }
    if (t.matches("[data-tick-all]")) {
      document.querySelectorAll('input[name="items"][data-league="' + t.dataset.tickAll + '"]').forEach(function (box) {
        box.checked = t.checked;
      });
      refresh();
    }
  });
  bar.querySelectorAll("[data-shortcut]").forEach(function (b) {
    b.addEventListener("click", function () {
      var parts = b.dataset.value.split("T");
      bar.querySelector('[name="date"]').value = parts[0];
      bar.querySelector('[name="time"]').value = parts[1];
      bar.querySelector('[name="zone"]').value = b.dataset.zone;
    });
  });
  refresh();
})();
