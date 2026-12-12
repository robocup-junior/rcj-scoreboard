// The rule graph editor's canvas height (templates/rule_graph/editor.html). The canvas is as wide as the card, like
// every card of the page; the browser's own bottom-right resize handle (vertical only, rule_graph.css) sets its
// inline height. "Default size" [data-rg-size-reset] puts the height back. The height is kept for this browser and
// put back on load; a canvas that starts big (data-rg-start-full: a league's whole graph) starts tall.
// shortcut: kept in localStorage, not per account like the calendar grid: a library rule set has no
// tournament to keep a preference under. Upgrade if the size must follow the user across browsers.
(function () {
  "use strict";
  var canvas = document.querySelector("[data-rg-canvas]");
  if (!canvas) return;
  var KEY = "rcj:rule-graph:size:2";
  var reset = document.querySelector("[data-rg-size-reset]");
  var last = "";

  function tall() {
    return Math.max(480, Math.round(window.innerHeight * 0.8)) + "px";
  }

  function remember() {
    last = canvas.style.height;
    try {
      var h = parseInt(canvas.style.height, 10) || null;
      if (!h) localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, JSON.stringify({ h: h }));
    } catch (e) { /* the size just is not remembered */ }
  }

  var saved = null;
  try { saved = JSON.parse(localStorage.getItem(KEY)); } catch (e) { /* no stored size: the default one */ }
  if (saved && saved.h) canvas.style.height = saved.h + "px";
  else if (canvas.hasAttribute("data-rg-start-full")) canvas.style.height = tall();
  last = canvas.style.height;

  if (window.ResizeObserver) {
    var timer;
    var first = true;
    new ResizeObserver(function () {
      if (first) { first = false; return; } // the page load is not a drag
      clearTimeout(timer);
      timer = setTimeout(function () { if (canvas.style.height !== last) remember(); }, 300);
    }).observe(canvas);
  }

  if (reset) reset.addEventListener("click", function () {
    canvas.style.height = canvas.hasAttribute("data-rg-start-full") ? tall() : "";
    canvas.style.width = "";
    localStorage.removeItem(KEY);
    last = canvas.style.height;
    if (window.rcjToast) window.rcjToast("Editor size reset to the default", { level: "success" });
  });
})();
