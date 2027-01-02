// The rule graph editor's selection tools (templates/rescue/rule_set_editor.html): a rubber band, moving the
// selection with the arrow keys, duplicate, and one-step undo for moves and duplicates. Builds on
// rule_graph_editor.js, rule_graph_canvas.js and rule_graph_view.js. What it adds on RuleGraph:
//   RuleGraph.history.moved(before)  the canvas calls it before a drag moves nodes: before is {id: {x, y}}
//   RuleGraph.history.undo()         undo the last move or duplicate (Ctrl/Cmd+Z); Delete keeps its own Undo toast
//   RuleGraph.duplicate()            copy the selected nodes (see below); returns the new node ids
// Shift+drag on the empty canvas draws a rubber band: every node it touches joins the selection (the
// nodes already selected stay). The arrow keys on a focused node move every selected node by 10 graph px
// (Shift: 50); a burst of presses is one undo step, as is one drag and one duplicate. The undo stack lives in
// memory (50 steps) and each step puts back only what it touched: positions, or the removal of the copies.
// Duplicate (Ctrl/Cmd+D on the canvas or a node, or the toolbar button [data-rg-duplicate]) copies the selected
// nodes with their settings and label but not their bind (a copy is wired later, in the map builder or judge
// screen designer; until then the check gives it the no-binds note), 40 graph px down and right,
// with the links between them re-pointed to the copies; links to other nodes are not copied. The Final
// score is never copied. The copies become the selection. It only edits the draft. The toolbar's Connect button
// ([data-rg-connect-selected], enabled while a node is selected) opens the Connect pop-up of the last selected node; C on a focused node does the same.
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var canvas = document.querySelector("[data-rg-canvas]");
  if (!RG || !canvas || !RG.view) return;

  var MAX_UNDO = 50;
  var BURST = 800;   // ms between arrow presses that still make one undo step
  var OFFSET = 40;
  var KEY_STEP = 10;
  var KEY_BIG = 50;
  var DRAG_AFTER = RG.DRAG_AFTER;
  var findNode = RG.findNode;
  var stack = [];
  var burst = null;
  var band = null;
  var button = document.querySelector("[data-rg-duplicate]");
  var bandEl = document.createElement("div");
  bandEl.className = "rg-band";
  bandEl.hidden = true;
  RG.view.clip.appendChild(bandEl);

  function selectedIds() {
    return RG.state.selected.filter(function (s) { return s.kind === "node"; }).map(function (s) { return s.id; });
  }

  function push(entry) {
    stack.push(entry);
    if (stack.length > MAX_UNDO) stack.shift();
  }

  // ---- undo ------------------------------------------------------------------------------------
  RG.history = {
    moved: function (before) {
      var copy = {};
      Object.keys(before).forEach(function (id) { copy[id] = { x: before[id].x, y: before[id].y }; });
      burst = null;
      push({ moves: copy });
    },
    undo: function () {
      var entry = stack.pop();
      burst = null;
      if (!entry) { RG.say(gettext("Nothing to undo.")); return; }
      if (entry.moves) {
        RG.update(function (graph) {
          Object.keys(entry.moves).forEach(function (id) {
            var node = findNode(graph, id);
            if (node) node.pos = { x: entry.moves[id].x, y: entry.moves[id].y };
          });
        });
        RG.say(gettext("Undid the move."));
        return;
      }
      var gone = {};
      entry.nodes.forEach(function (id) { gone[id] = true; });
      RG.update(function (graph) {
        graph.nodes = graph.nodes.filter(function (n) { return !gone[n.id]; });
        graph.links = graph.links.filter(function (l) { return !gone[l.from.node] && !gone[l.to.node]; });
      });
      RG.setSelection(RG.state.selected.filter(function (s) { return s.kind !== "node" || !gone[s.id]; }), "quiet");
      canvas.focus({ preventScroll: true });
      RG.say(gettext("Undid the duplicate."));
    },
  };

  // ---- the arrow keys move the selection ------------------------------------------------------
  function moveBy(ids, dx, dy) {
    var nodes = ids.map(function (id) { return findNode(RG.state.graph, id); }).filter(function (n) { return n && n.pos; });
    if (!nodes.length) return;
    var least = { x: Infinity, y: Infinity };
    nodes.forEach(function (n) { least.x = Math.min(least.x, n.pos.x); least.y = Math.min(least.y, n.pos.y); });
    dx = Math.max(dx, -least.x);
    dy = Math.max(dy, -least.y);
    if (!dx && !dy) return;
    var key = ids.join("\n");
    var now = Date.now();
    if (!(burst && burst.key === key && now - burst.at < BURST && stack[stack.length - 1] === burst.entry)) {
      var before = {};
      nodes.forEach(function (n) { before[n.id] = { x: n.pos.x, y: n.pos.y }; });
      burst = { key: key, entry: { moves: before }, at: now };
      push(burst.entry);
    }
    burst.at = now;
    RG.update(function (graph) {
      nodes.forEach(function (n) {
        var node = findNode(graph, n.id);
        node.pos = { x: node.pos.x + dx, y: node.pos.y + dy };
      });
    });
    RG.say(interpolate(ngettext("Moved %(count)s node.", "Moved %(count)s nodes.", nodes.length), { count: nodes.length }, true));
  }

  canvas.addEventListener("keydown", function (ev) {
    var mod = ev.ctrlKey || ev.metaKey;
    if (mod && !ev.altKey && !ev.shiftKey && ev.key.toLowerCase() === "d") {
      ev.preventDefault(); // not the browser's bookmark dialog
      RG.duplicate();
      return;
    }
    var el = ev.target;
    if (mod || ev.altKey || !el.classList || !el.classList.contains("rg-node") || ev.key.indexOf("Arrow") !== 0) return; // not translated
    ev.preventDefault();
    var step = ev.shiftKey ? KEY_BIG : KEY_STEP;
    var ids = selectedIds();
    if (ids.indexOf(el.dataset.rgId) === -1) ids = [el.dataset.rgId]; // a focused node that is not selected moves alone
    moveBy(ids, ev.key === "ArrowLeft" ? -step : ev.key === "ArrowRight" ? step : 0,
      ev.key === "ArrowUp" ? -step : ev.key === "ArrowDown" ? step : 0);
    RG.view.reveal(el);
  });

  document.addEventListener("keydown", function (ev) {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || ev.shiftKey || ev.key.toLowerCase() !== "z") return;
    var t = ev.target;
    if (!(t === document.body || (t.closest && t.closest("#rg-canvas-card")))) return;
    if (t.closest && t.closest("input, textarea, select, dialog, [contenteditable]")) return;
    ev.preventDefault();
    RG.history.undo();
  });

  // ---- duplicate -----------------------------------------------------------------------------
  function copyOf(value) {
    return JSON.parse(JSON.stringify(value));
  }

  RG.duplicate = function () {
    var graph = RG.state.graph;
    var chosen = selectedIds();
    if (!chosen.length) { RG.say(gettext("Select a node to duplicate first."), true); return []; }
    var originals = graph.nodes.filter(function (n) { return chosen.indexOf(n.id) !== -1 && ((RG.palette.types[n.type] || {}).kind !== "final"); });
    var skipped = chosen.length > originals.length;
    if (!originals.length) { RG.say(gettext("The final score node cannot be duplicated"), true); return []; }
    var ids = {};
    var copies = originals.map(function (n) {
      var c = copyOf(n);
      c.id = RG.newId(n.type);
      if (c.binds) c.binds = "";
      ids[n.id] = c.id;
      if (n.pos) c.pos = { x: n.pos.x + OFFSET, y: n.pos.y + OFFSET };
      RG.state.ports[c.id] = copyOf(RG.state.ports[n.id] || []); // drawn at once; the next check replaces them
      if (RG.state.summaries[n.id]) RG.state.summaries[c.id] = RG.state.summaries[n.id];
      return c;
    });
    var links = graph.links.filter(function (l) { return ids[l.from.node] && ids[l.to.node]; }).map(function (l) {
      var c = copyOf(l);
      c.id = RG.newId("l");
      c.from.node = ids[l.from.node];
      c.to.node = ids[l.to.node];
      return c;
    });
    var added = copies.map(function (c) { return c.id; });
    RG.update(function (g) {
      copies.forEach(function (c) { g.nodes.push(c); });
      links.forEach(function (l) { g.links.push(l); });
    });
    burst = null;
    push({ nodes: added });
    RG.setSelection(added.map(function (id) { return { kind: "node", id: id }; }));
    var text = added.length === 1
      ? interpolate(gettext("Duplicated %(name)s."), { name: copies[0].label || copies[0].type }, true)
      : interpolate(ngettext("Duplicated %(count)s node.", "Duplicated %(count)s nodes.", added.length), { count: added.length }, true);
    RG.say(skipped ? text + " " + gettext("The final score node cannot be duplicated.") : text);
    return added;
  };

  if (button) {
    var sync = function () { button.disabled = !selectedIds().length; };
    button.addEventListener("click", function () { RG.duplicate(); });
    RG.on("select", sync);
    sync();
  }

  // The toolbar's Connect: the Connect pop-up of the selected node (the last one, when several are selected).
  var connectButton = document.querySelector("[data-rg-connect-selected]");
  if (connectButton) {
    var chosen = function () { // the last node of the selection
      var nodes = selectedIds();
      return nodes.length ? nodes[nodes.length - 1] : "";
    };
    var syncConnect = function () {
      var node = findNode(RG.state.graph, chosen());
      connectButton.disabled = !node;
      var name = node ? node.label || ((RG.palette.types || {})[node.type] || {}).label || node.type : "";
      connectButton.title = node
        ? interpolate(gettext("Wire “%(name)s” to others without a mouse"), { name: name }, true) : gettext("Select a node to wire");
      connectButton.setAttribute("aria-label", node
        ? interpolate(gettext("Connect “%(name)s”"), { name: name }, true) : pgettext("rule graph", "Connect"));
    };
    connectButton.addEventListener("click", function () { RG.open("node", chosen(), "", "connect"); });
    RG.on("select", syncConnect);
    RG.on("change", syncConnect);
    syncConnect();
  }

  // ---- rubber band: Shift+drag on the empty canvas -------------------------------------------------
  function bandRect(ev) {
    var r = RG.view.clip.getBoundingClientRect();
    var x0 = Math.min(band.x, ev.clientX);
    var y0 = Math.min(band.y, ev.clientY);
    return { left: x0, top: y0, right: Math.max(band.x, ev.clientX), bottom: Math.max(band.y, ev.clientY), ox: r.left, oy: r.top };
  }

  function touched(rect) {
    return Array.prototype.filter.call(RG.view.layer.querySelectorAll(".rg-node"), function (el) {
      var r = el.getBoundingClientRect();
      return r.left < rect.right && r.right > rect.left && r.top < rect.bottom && r.bottom > rect.top;
    });
  }

  function endBand() {
    if (!band) return;
    if (canvas.hasPointerCapture && canvas.hasPointerCapture(band.id)) canvas.releasePointerCapture(band.id);
    bandEl.hidden = true;
    Array.prototype.forEach.call(RG.view.layer.querySelectorAll(".is-banded"), function (e) { e.classList.remove("is-banded"); });
    band = null;
  }

  canvas.addEventListener("pointerdown", function (ev) {
    if (ev.button !== 0 || !ev.shiftKey || ev.pointerType === "touch" || ev.isPrimary === false) return;
    if (!RG.view.isEmpty(ev.target) || RG.view.onGrip(ev)) return;
    band = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, active: false };
    canvas.setPointerCapture(ev.pointerId);
  });

  canvas.addEventListener("pointermove", function (ev) {
    if (!band || ev.pointerId !== band.id) return;
    if (!band.active) {
      if (Math.hypot(ev.clientX - band.x, ev.clientY - band.y) < DRAG_AFTER) return;
      band.active = true;
      bandEl.hidden = false;
    }
    var rect = bandRect(ev);
    bandEl.style.left = rect.left - rect.ox + "px";
    bandEl.style.top = rect.top - rect.oy + "px";
    bandEl.style.width = rect.right - rect.left + "px";
    bandEl.style.height = rect.bottom - rect.top + "px";
    var hit = touched(rect);
    Array.prototype.forEach.call(RG.view.layer.querySelectorAll(".rg-node"), function (e) {
      e.classList.toggle("is-banded", hit.indexOf(e) !== -1);
    });
  });

  canvas.addEventListener("pointerup", function (ev) {
    if (!band || ev.pointerId !== band.id) return;
    if (band.active) {
      var hit = touched(bandRect(ev)).map(function (e) { return { kind: "node", id: e.dataset.rgId }; });
      var kept = RG.state.selected.filter(function (s) {
        return !hit.some(function (h) { return h.kind === s.kind && h.id === s.id; });
      });
      RG.view.swallowClick = true; // a band is not a click
      endBand();
      RG.setSelection(kept.concat(hit), "quiet");
      var total = kept.length + hit.length;
      RG.say(!total ? gettext("Nothing selected.")
        : interpolate(ngettext("Selected %(count)s item.", "Selected %(count)s items.", total), { count: total }, true));
    } else endBand();
  });
  canvas.addEventListener("pointercancel", endBand);
})();
