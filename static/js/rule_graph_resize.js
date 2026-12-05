// The rule graph canvas's size (templates/rescue/rule_set_editor.html). The browser's own bottom-right
// resize handle (rule_graph.css) sets the inline width and height; this keeps them for this browser
// and puts them back on load, and the "Default size" button [data-rg-size-reset] clears them.
// shortcut: kept in localStorage, not per account like the calendar grid: a library rule set has no
// tournament to keep a preference under. Upgrade if the size must follow the user across browsers.
(function () {
  "use strict";
  var canvas = document.querySelector("[data-rg-canvas]");
  if (!canvas) return;
  var KEY = "rcj:rule-graph:size";
  var reset = document.querySelector("[data-rg-size-reset]");

  function size() { return canvas.style.width + "|" + canvas.style.height; }

  try {
    var saved = JSON.parse(localStorage.getItem(KEY));
    if (saved && saved.w) canvas.style.width = saved.w + "px";
    if (saved && saved.h) canvas.style.height = saved.h + "px";
  } catch (e) { /* no stored size: the default one */ }
  var last = size();

  function remember() {
    last = size();
    try {
      if (last === "|") localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, JSON.stringify({
        w: parseInt(canvas.style.width, 10) || null,
        h: parseInt(canvas.style.height, 10) || null,
      }));
    } catch (e) { /* the size just is not remembered */ }
  }

  if (window.ResizeObserver) {
    var timer;
    var first = true;
    new ResizeObserver(function () {
      if (first) { first = false; return; } // the page load is not a drag
      clearTimeout(timer);
      timer = setTimeout(function () { if (size() !== last) remember(); }, 300);
    }).observe(canvas);
  }

  if (reset) reset.addEventListener("click", function () {
    canvas.style.width = "";
    canvas.style.height = "";
    remember();
    if (window.rcjToast) window.rcjToast("Canvas size reset to the default", { level: "success" });
  });
})();
