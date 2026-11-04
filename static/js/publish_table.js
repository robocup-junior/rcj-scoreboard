// The stage publish table (templates/soccer/publish.html): ticking, the section header boxes,
// and the apply button that is only live while something is ticked.
(function () {
  "use strict";
  var form = document.getElementById("publish-form");
  var button = document.getElementById("publish-selected");
  if (!form || !button) return;

  function boxes() { return Array.prototype.slice.call(form.querySelectorAll("input[name=matches]")); }
  function heads() { return Array.prototype.slice.call(form.querySelectorAll(".publish-all")); }
  function group(head) { return Array.prototype.slice.call(form.querySelectorAll("input." + head.dataset.group)); }

  // One place that reads the ticks: the apply button, and each section header (ticked when all
  // its matches are, half-way when some are).
  function sync() {
    button.disabled = !boxes().some(function (c) { return c.checked; });
    heads().forEach(function (head) {
      var rows = group(head), n = rows.filter(function (c) { return c.checked; }).length;
      head.checked = rows.length > 0 && n === rows.length;
      head.indeterminate = n > 0 && n < rows.length;
    });
  }
  function setAll(on) { boxes().forEach(function (c) { c.checked = on; }); sync(); }

  boxes().forEach(function (c) { c.addEventListener("change", sync); });
  // Tick the children first, then sync: the other order left the button stale.
  heads().forEach(function (head) {
    head.addEventListener("change", function () {
      group(head).forEach(function (c) { c.checked = head.checked; });
      sync();
    });
  });
  document.getElementById("publish-select-all").addEventListener("click", function () { setAll(true); });
  document.getElementById("publish-clear").addEventListener("click", function () { setAll(false); });
  window.rcjPublishTable = { boxes: boxes, sync: sync };
  sync();
})();
