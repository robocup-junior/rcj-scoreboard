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
    if (window.rcjToast) window.rcjToast(gettext("Editor size reset to the default"), { level: "success" });
  });
})();

// The kinds of link and how a port shows them (templates/rule_graph/editor.html). A link is one of the kinds the
// server lists in RuleGraph.palette.linkTypes: Number, Yes / no, Numbers per row, Yes / no per row, Judges' scores;
// each has one color. A port shows the kinds it can still take (an input) or give (an output), one part per kind
// (the server works them out, RuleGraph.state.ports[node][i].kinds); once it has links it shows the kinds of its
// links. What it adds on RuleGraph:
//   RuleGraph.kinds.info(kind)       {label, word, color} of a kind (word: the label inside a sentence)
//   RuleGraph.kinds.linkKind(link)   the kind a link carries: its type, per row when it comes out of a column
//   RuleGraph.kinds.dot(kinds, many, solid)  the .rg-dot element of a port: a round dot (a tall slot when many), split
//                                    into one band per kind, a ring when hollow and filled when solid
//   RuleGraph.kinds.words(kinds, all)  "number or numbers per row"; with all "number and numbers per row"
(function () {
  "use strict";
  var RG = window.RuleGraph;
  if (!RG) return;

  var SVG_NS = "http://www.w3.org/2000/svg";
  var W = 11; // the dot's width in px; a slot is SLOT_H tall
  var DOT_H = 11;
  var SLOT_H = 20;
  var RING = 2.5;
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};

  function info(kind) {
    return linkTypes[kind] || { label: kind, word: kind, color: "#6b6361" };
  }

  function carriesRows(end) {
    return RG.state.rowNodes.indexOf(end.node) !== -1 ||
      (RG.state.ports[end.node] || []).some(function (p) { return p.id === end.port && p.shape === "row"; });
  }

  function linkKind(link) {
    if (link.type === "scores") return "scores";
    return carriesRows(link.from) ? link.type + "_rows" : link.type;
  }

  function words(kinds, all) {
    return kinds.map(function (kind) { return info(kind).word; }).reduce(function (first, second) {
      return interpolate(all ? gettext("%(first)s and %(second)s") : gettext("%(first)s or %(second)s"),
        { first: first, second: second }, true);
    });
  }

  var el = window.rcj.svg;

  // The ring or the solid shape, whole; each band shows its part of it.
  function shape(height, color, solid) {
    var half = RING / 2;
    var path = el("rect", {
      x: half, y: half, width: W - RING, height: height - RING, rx: height === DOT_H ? (W - RING) / 2 : 4.75,
      "stroke-width": RING, stroke: color,
    });
    path.style.fill = solid ? color : "var(--surface)";
    return path;
  }

  function dot(kinds, many, solid) {
    var height = many ? SLOT_H : DOT_H;
    var box = document.createElement("span");
    box.className = "rg-dot";
    var svg = el("svg", { width: W, height: height, viewBox: "0 0 " + W + " " + height, "aria-hidden": "true" });
    var band = height / kinds.length;
    kinds.forEach(function (kind, i) {
      // A nested <svg> clips to its own box: one band of the shape.
      var part = el("svg", { x: 0, y: i * band, width: W, height: band, viewBox: "0 " + i * band + " " + W + " " + band });
      part.appendChild(shape(height, info(kind).color, solid));
      svg.appendChild(part);
    });
    box.appendChild(svg);
    return box;
  }

  RG.kinds = { info: info, linkKind: linkKind, dot: dot, words: words };
})();

// The rule graph editor's viewport (templates/rescue/rule_set_editor.html). The canvas is a window onto
// the graph: it never scrolls. Everything is drawn in one content layer that is moved and scaled with a
// CSS transform, so a point of the graph (x, y) is at  box + (view.x, view.y) + zoom * (x, y).  Loaded
// before rule_graph_canvas.js, which draws into the layer, and after rule_graph_resize.js, so the canvas has its size
// before the view is restored (a resize later moves the view: see the ResizeObserver below). What it adds on RuleGraph:
//   RuleGraph.view.layer           the transformed content layer (nodes and the SVG of links go in it)
//   RuleGraph.view.clip            the clipping box around it (overlays that must not move go in it)
//   RuleGraph.view.scale()         the zoom factor (0.1 to 2)
//   RuleGraph.view.toGraph(clientX, clientY)  a screen point as a point of the graph
//   RuleGraph.view.centre()        the middle of what is in view, as a point of the graph
//   RuleGraph.view.zoomTo(k, clientX, clientY)  zoom to k around a screen point (default: the middle)
//   RuleGraph.view.fit()           everything in view with a margin, never larger than 100%
//   RuleGraph.view.set(x, y, k)    set the view (graph point (0, 0) at x, y px from the corner, zoom k)
//   RuleGraph.view.reveal(element, page)  pan the least that shows an element (true if it panned); page also scrolls the page to the canvas
//   RuleGraph.view.isEmpty(target) / onGrip(event)  pointer targets: bare canvas / the browser's resize corner
//   RuleGraph.view.get()           {x, y, k}: the view as it is
//   RuleGraph.view.swallowClick    true after a pan or a rubber band: the click that follows is not a click
//   RuleGraph.view.start() / settle()  canvas.js: the first view / the graph moved under a view nobody chose
// Input: wheel (and Ctrl+wheel, a trackpad pinch) zooms around the pointer and keeps the page still;
// a left drag on the empty canvas or a middle drag anywhere pans; on the focused canvas the arrow keys
// pan (Shift: further) and + / - / 0 zoom; two fingers pan and pinch (one finger scrolls the page).
// The view is kept per rule set in sessionStorage (rcj:rule-graph:view:<id>), never in the graph.
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var canvas = document.querySelector("[data-rg-canvas]");
  if (!RG || !canvas) return;

  var MIN = 0.1;
  var MAX = 2;
  var STEP = 1.25;       // a click on + or -, a key press
  var MARGIN = 32;       // what Fit leaves free around the graph, in px
  var PAN_STEP = 60;
  var PAN_BIG = 300;
  var DRAG_AFTER = RG.DRAG_AFTER;
  var DOT = 18;          // the background dots' spacing at 100%
  var form = document.getElementById("rule-editor-form");
  var KEY = "rcj:rule-graph:view:" + ((form && form.dataset.rgViewKey) || "");
  var v = { x: 0, y: 0, k: 1 };
  var started = false;
  var fresh = true;      // nobody has panned or zoomed, and nothing was stored: the view follows the graph
  var pan = null;
  var touches = null;    // the two-finger gesture, while there is one

  var clip = document.createElement("div");
  clip.className = "rg-view";
  var layer = document.createElement("div");
  layer.className = "rg-inner";
  clip.appendChild(layer);
  canvas.appendChild(clip);

  var view = {
    layer: layer,
    clip: clip,
    swallowClick: false,
    scale: function () { return v.k; },
    get: function () { return { x: v.x, y: v.y, k: v.k }; },
  };
  RG.view = view;

  var out = document.querySelector("[data-rg-zoom-out]");
  var inn = document.querySelector("[data-rg-zoom-in]");
  var pct = document.querySelector("[data-rg-zoom-pct]");
  var fitButton = document.querySelector("[data-rg-zoom-fit]");

  function box() {
    var r = canvas.getBoundingClientRect();
    return { left: r.left + canvas.clientLeft, top: r.top + canvas.clientTop, w: canvas.clientWidth, h: canvas.clientHeight };
  }

  function clamp(k) {
    return Math.min(MAX, Math.max(MIN, k));
  }

  function save() {
    try {
      sessionStorage.setItem(KEY, JSON.stringify({ x: Math.round(v.x * 10) / 10, y: Math.round(v.y * 10) / 10, k: Math.round(v.k * 1000) / 1000 }));
    } catch (e) { /* the view just is not remembered */ }
  }

  function apply(user) {
    if (user) fresh = false;
    layer.style.transform = "translate(" + v.x + "px, " + v.y + "px) scale(" + v.k + ")";
    var dot = DOT * v.k;
    while (dot < 9) dot *= 2; // dots stay readable when zoomed far out
    canvas.style.backgroundSize = dot + "px " + dot + "px";
    canvas.style.backgroundPosition = v.x + "px " + v.y + "px";
    var percent = Math.round(v.k * 100);
    if (pct) {
      pct.textContent = percent + "%";
      pct.setAttribute("aria-label", interpolate(gettext("Zoom %(percent)s%. Reset to 100%"), { percent: percent }, true));
    }
    if (out) out.disabled = v.k <= MIN + 1e-9;
    if (inn) inn.disabled = v.k >= MAX - 1e-9;
    if (started && !fresh) save();
  }

  view.set = function (x, y, k) {
    v.x = x;
    v.y = y;
    v.k = clamp(k);
    apply(true);
  };

  view.toGraph = function (cx, cy) {
    var b = box();
    return { x: (cx - b.left - v.x) / v.k, y: (cy - b.top - v.y) / v.k };
  };

  view.centre = function () {
    var b = box();
    return view.toGraph(b.left + b.w / 2, b.top + b.h / 2);
  };

  view.zoomTo = function (k, cx, cy) {
    var b = box();
    if (cx == null) { cx = b.left + b.w / 2; cy = b.top + b.h / 2; }
    var next = clamp(k);
    var gx = (cx - b.left - v.x) / v.k;
    var gy = (cy - b.top - v.y) / v.k;
    v.k = next;
    v.x = cx - b.left - gx * next;
    v.y = cy - b.top - gy * next;
    apply(true);
  };

  function panBy(dx, dy) {
    v.x += dx;
    v.y += dy;
    apply(true);
  }

  // The node boxes in graph px: layout sizes, which the transform does not change.
  function bounds() {
    var nodes = layer.querySelectorAll(".rg-node");
    if (!nodes.length) return null;
    var r = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity };
    Array.prototype.forEach.call(nodes, function (e) {
      r.x0 = Math.min(r.x0, e.offsetLeft);
      r.y0 = Math.min(r.y0, e.offsetTop);
      r.x1 = Math.max(r.x1, e.offsetLeft + e.offsetWidth);
      r.y1 = Math.max(r.y1, e.offsetTop + e.offsetHeight);
    });
    return r;
  }

  // Everything in view, centred. A small graph stays at 100% (it is not blown up to fill the box).
  view.fit = function (user) {
    var b = box();
    var r = bounds();
    if (!r || !b.w || !b.h) {
      v.x = 0; v.y = 0; v.k = 1;
    } else {
      var w = r.x1 - r.x0;
      var h = r.y1 - r.y0;
      v.k = clamp(Math.min(1, (b.w - 2 * MARGIN) / w, (b.h - 2 * MARGIN) / h));
      // Centred when it fits; when even the smallest zoom cannot show it all, start at its top left edge.
      v.x = w * v.k > b.w - 2 * MARGIN ? MARGIN - r.x0 * v.k : b.w / 2 - (r.x0 + w / 2) * v.k;
      v.y = h * v.k > b.h - 2 * MARGIN ? MARGIN - r.y0 * v.k : b.h / 2 - (r.y0 + h / 2) * v.k;
    }
    apply(user !== false);
  };

  view.start = function () {
    var saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(KEY)); } catch (e) { /* none stored */ }
    started = true;
    if (saved && isFinite(saved.x) && isFinite(saved.y) && isFinite(saved.k) && saved.k >= MIN && saved.k <= MAX) {
      v.x = saved.x; v.y = saved.y; v.k = saved.k;
      apply(true); // a stored view is a chosen one
    } else {
      view.fit(false);
    }
  };

  // The graph was rearranged (overlaps pushed apart) under a view nobody chose: fit again.
  view.settle = function () {
    if (fresh && started) view.fit(false);
  };

  view.isEmpty = function (target) {
    return target === canvas || target === clip || target === layer || (target.classList && target.classList.contains("rg-links"));
  };

  // The browser's own resize corner, bottom right.
  view.onGrip = function (ev) {
    var r = canvas.getBoundingClientRect();
    return r.right - ev.clientX < 16 && r.bottom - ev.clientY < 16;
  };

  view.reveal = function (el, page) {
    if (page) canvas.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    var b = box();
    var r = el.getBoundingClientRect();
    var dx = 0;
    var dy = 0;
    var m = 24;
    if (r.left < b.left + m) dx = b.left + m - r.left;
    else if (r.right > b.left + b.w - m) dx = Math.max(b.left + b.w - m - r.right, b.left + m - r.left);
    if (r.top < b.top + m) dy = b.top + m - r.top;
    else if (r.bottom > b.top + b.h - m) dy = Math.max(b.top + b.h - m - r.bottom, b.top + m - r.top);
    if (!dx && !dy) return false;
    panBy(dx, dy);
    return true;
  };

  // ---- toolbar -----------------------------------------------------------------------------------
  if (out) out.addEventListener("click", function () { view.zoomTo(v.k / STEP); });
  if (inn) inn.addEventListener("click", function () { view.zoomTo(v.k * STEP); });
  if (pct) pct.addEventListener("click", function () { view.zoomTo(1); });
  if (fitButton) fitButton.addEventListener("click", function () { view.fit(true); });

  // ---- wheel: zoom around the pointer, and the page stays where it is ------------------------------
  canvas.addEventListener("wheel", function (ev) {
    ev.preventDefault();
    var d = ev.deltaY * (ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? canvas.clientHeight : 1);
    if (!d) return;
    // Ctrl+wheel is a trackpad pinch (small deltas, 0.01 a pixel) unless it is a mouse wheel notch (100): that steps like a plain notch.
    var rate = ev.ctrlKey && Math.abs(d) < 50 ? 0.01 : 0.0015;
    view.zoomTo(v.k * Math.exp(-d * rate), ev.clientX, ev.clientY);
  }, { passive: false });

  // ---- keyboard: only the canvas itself or a node has the keys (a port keeps its own) -------------------
  canvas.addEventListener("keydown", function (ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    var onCanvas = ev.target === canvas;
    var onNode = ev.target.classList && ev.target.classList.contains("rg-node");
    if (!onCanvas && !onNode) return;
    var key = ev.key;
    if (key === "+" || key === "=") view.zoomTo(v.k * STEP);
    else if (key === "-" || key === "_") view.zoomTo(v.k / STEP);
    else if (key === "0") view.zoomTo(1);
    else if (onCanvas && key.indexOf("Arrow") === 0) { // not translated
      var s = ev.shiftKey ? PAN_BIG : PAN_STEP;
      // The arrow moves the view, so the graph goes the other way.
      panBy(key === "ArrowLeft" ? s : key === "ArrowRight" ? -s : 0, key === "ArrowUp" ? s : key === "ArrowDown" ? -s : 0);
    } else return;
    ev.preventDefault();
  });

  // ---- pan with the mouse: left button on the empty canvas, middle button anywhere ---------------------
  function endPan() {
    if (!pan) return;
    if (canvas.hasPointerCapture && canvas.hasPointerCapture(pan.id)) canvas.releasePointerCapture(pan.id);
    canvas.classList.remove("is-panning");
    pan = null;
  }

  // The middle button would start the browser's autoscroll (and paste on Linux): leave it to the pan.
  canvas.addEventListener("mousedown", function (ev) { if (ev.button === 1) ev.preventDefault(); });
  canvas.addEventListener("auxclick", function (ev) { if (ev.button === 1) ev.preventDefault(); });

  canvas.addEventListener("pointerdown", function (ev) {
    view.swallowClick = false;
    if (ev.pointerType === "touch" || ev.isPrimary === false) return; // two fingers: see below
    var middle = ev.button === 1;
    if (!middle && (ev.button !== 0 || ev.shiftKey || !view.isEmpty(ev.target))) return; // Shift: the rubber band
    if (view.onGrip(ev)) return;
    pan = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, vx: v.x, vy: v.y, active: false, middle: middle };
    canvas.setPointerCapture(ev.pointerId);
  });

  canvas.addEventListener("pointermove", function (ev) {
    if (!pan || ev.pointerId !== pan.id) return;
    var dx = ev.clientX - pan.x;
    var dy = ev.clientY - pan.y;
    if (!pan.active) {
      if (Math.hypot(dx, dy) < DRAG_AFTER) return;
      pan.active = true;
      canvas.classList.add("is-panning");
    }
    v.x = pan.vx + dx;
    v.y = pan.vy + dy;
    apply(true);
  });

  canvas.addEventListener("pointerup", function (ev) {
    if (!pan || ev.pointerId !== pan.id) return;
    // A pan is not a click: it must not clear the selection. The middle button makes no click.
    if (pan.active && !pan.middle) view.swallowClick = true;
    endPan();
  });
  canvas.addEventListener("pointercancel", endPan);

  // ---- touch: one finger scrolls the page (touch-action: pan-y), two fingers pan and pinch ---------------
  function centreOf(list) {
    var a = list[0];
    var b = list[1];
    return { x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2, d: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) || 1 };
  }

  canvas.addEventListener("touchstart", function (ev) {
    if (ev.touches.length !== 2) { touches = null; return; }
    var c = centreOf(ev.touches);
    var p = view.toGraph(c.x, c.y);
    touches = { d: c.d, k: v.k, gx: p.x, gy: p.y };
  }, { passive: true });

  // Not passive: with two fingers down the browser must not scroll or zoom the page itself.
  canvas.addEventListener("touchmove", function (ev) {
    if (!touches || ev.touches.length !== 2) return;
    ev.preventDefault();
    var c = centreOf(ev.touches);
    var b = box();
    v.k = clamp(touches.k * c.d / touches.d);
    v.x = c.x - b.left - touches.gx * v.k;
    v.y = c.y - b.top - touches.gy * v.k;
    apply(true);
  }, { passive: false });

  ["touchend", "touchcancel"].forEach(function (name) {
    canvas.addEventListener(name, function (ev) { if (ev.touches.length !== 2) touches = null; });
  });

  // ---- resizing the canvas (the handle, the window): keep what is in the middle in the middle
  var size = null; // the first callback is the canvas as the page finished loading (resize.js may have sized it)
  if (window.ResizeObserver) {
    new ResizeObserver(function () {
      var w = canvas.clientWidth;
      var h = canvas.clientHeight;
      var first = !size;
      if (!first && w === size.w && h === size.h) return;
      var dw = first ? 0 : w - size.w;
      var dh = first ? 0 : h - size.h;
      size = { w: w, h: h };
      if (!started) return;
      if (fresh) view.fit(false);
      else if (!first) { v.x += dw / 2; v.y += dh / 2; apply(false); }
    }).observe(canvas);
  }

  apply(false);
})();
