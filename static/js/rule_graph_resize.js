// The rule graph editor's size (templates/rule_graph/editor.html). The browser's own bottom-right
// resize handle on the canvas (rule_graph.css) sets its inline width and height. Dragging it wider than
// the card has room for widens the whole workspace (card and side column) with it, up to the window;
// "Full width" [data-rg-size-full] takes the whole window at once, and "Default size" [data-rg-size-reset]
// puts everything back. The size is kept for this browser and put back on load.
// shortcut: kept in localStorage, not per account like the calendar grid: a library rule set has no
// tournament to keep a preference under. Upgrade if the size must follow the user across browsers.
(function () {
  "use strict";
  var canvas = document.querySelector("[data-rg-canvas]");
  var ws = document.querySelector(".rg-workspace");
  if (!canvas || !ws) return;
  var KEY = "rcj:rule-graph:size:2"; // 2: sizes stored for the old, narrower canvas (beside the palette) are dropped
  var full = document.querySelector("[data-rg-size-full]");
  var reset = document.querySelector("[data-rg-size-reset]");
  var wide = 0;       // the workspace's own width in px, 0 for the page's width
  var wantFull = false; // follows the window while true
  var last = "";

  // The widest the workspace may be: from its left edge to the window's right gutter, so the page never scrolls sideways.
  function room() {
    var page = ws.closest(".page");
    var gutter = page ? parseFloat(getComputedStyle(page).paddingRight) || 0 : 16;
    return Math.floor(document.documentElement.clientWidth - ws.getBoundingClientRect().left - gutter);
  }

  // Put the workspace at its wanted width, kept inside the window; the page's own width is the least.
  function fit() {
    var w = Math.min(wantFull ? Infinity : wide, room());
    ws.style.width = w > ws.parentElement.clientWidth ? w + "px" : "";
    if (full) full.setAttribute("aria-pressed", String(wantFull));
  }

  // The canvas was dragged to this width: the workspace follows it when the card has no room for it.
  function follow() {
    var cw = parseFloat(canvas.style.width);
    if (!cw) return;
    canvas.style.width = "";
    var target = ws.offsetWidth + cw - canvas.offsetWidth;
    wantFull = false;
    if (target > ws.parentElement.clientWidth) wide = target;
    else { wide = 0; canvas.style.width = cw + "px"; } // narrower than the card: the canvas alone
    fit();
  }

  function snapshot() { return [canvas.style.width, canvas.style.height, wide, wantFull].join("|"); }

  function remember() {
    last = snapshot();
    try {
      var w = parseInt(canvas.style.width, 10) || null;
      var h = parseInt(canvas.style.height, 10) || null;
      if (!w && !h && !wide && !wantFull) localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, JSON.stringify({ w: w, h: h, ww: Math.round(wide) || null, full: wantFull }));
    } catch (e) { /* the size just is not remembered */ }
  }

  try { localStorage.removeItem("rcj:rule-graph:size"); } catch (e) { /* nothing to drop */ }
  try {
    var saved = JSON.parse(localStorage.getItem(KEY));
    if (saved) {
      if (saved.h) canvas.style.height = saved.h + "px";
      wide = saved.ww || 0;
      wantFull = !!saved.full;
      if (saved.w) { canvas.style.width = saved.w + "px"; follow(); } // an older size: a canvas width
    }
  } catch (e) { /* no stored size: the default one */ }
  if (!saved && canvas.hasAttribute("data-rg-start-full")) { // a big graph starts as wide as the window
    canvas.style.height = Math.max(480, Math.round(window.innerHeight * 0.8)) + "px";
    wantFull = true;
  }
  fit();
  last = snapshot();

  if (window.ResizeObserver) {
    var timer;
    var first = true;
    new ResizeObserver(function () {
      if (first) { first = false; return; } // the page load is not a drag
      requestAnimationFrame(follow); // after layout: the observer must not resize what it watches
      clearTimeout(timer);
      timer = setTimeout(function () { if (snapshot() !== last) remember(); }, 300);
    }).observe(canvas);
  }
  window.addEventListener("resize", function () { follow(); fit(); });

  if (full) full.addEventListener("click", function () {
    canvas.style.width = "";
    canvas.style.height = Math.max(480, Math.round(window.innerHeight * 0.8)) + "px";
    wantFull = true;
    fit();
    remember();
  });

  if (reset) reset.addEventListener("click", function () {
    canvas.style.width = "";
    canvas.style.height = "";
    wide = 0;
    wantFull = false;
    fit();
    remember();
    if (window.rcjToast) window.rcjToast("Editor size reset to the default", { level: "success" });
  });
})();
