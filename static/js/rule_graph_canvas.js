// The rule graph editor's canvas and palette (templates/rescue/rule_set_editor.html). Draws the draft
// graph of window.RuleGraph (rule_graph_editor.js) as focusable HTML nodes over an SVG layer of links,
// adds nodes from the palette, drags nodes (only `pos` changes) and wires an output port to an input
// port. The server decides what may be wired (the `connect` action); the browser only dims ports of
// the wrong direction or type while dragging. What it adds on RuleGraph:
//   RuleGraph.addNode(type, at)  add a node of that palette type (defaults from the catalogue) at a
//                                free spot, select it and return its id; it opens no pop-up
// A click selects a node or link (Shift/Ctrl/Cmd adds to the selection, a click on the empty canvas
// clears it). It calls RuleGraph.open(kind, id) on a double click or Enter, and removes the selection
// (a node with its links, never the Final score) on Delete or Backspace, with an Undo toast that puts
// back only what was removed. A drag with the left button on the empty canvas, or with the middle
// button anywhere, pans it (mouse and pen; a touch keeps the browser's own scrolling). DOM it draws,
// inside [data-rg-canvas]:
//   .rg-node#rg-node-<id>     role=group, tabindex=0, data-rg-kind=node, data-rg-id; aria-current when
//                             selected; head .rg-node-head
//   .rg-port[data-node][data-port][data-dir][data-type]   button inside the node, with a .rg-dot
//   g.rg-link#rg-link-<id>    role=button, tabindex=0, aria-pressed=selected, data-rg-kind=link, data-rg-id
//   #rg-hint                  the live region beside the canvas: why a wire was refused
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var canvas = document.querySelector("[data-rg-canvas]");
  if (!RG || !canvas) return;

  var SVG_NS = "http://www.w3.org/2000/svg";
  var NODE_W = 200;
  var HEAD_H = 40;
  var ROW_H = 24;
  var LAYER_DX = 280;
  var GAP = 16;
  var MARGIN = 40;
  var DRAG_AFTER = 4;
  var KEPT = "The final score node cannot be removed";
  var HINT = "Drag from an output port (right of a node) to an input port (left of another) to wire them. " +
    "Click selects (Shift-click adds), double-click or Enter changes, Delete removes.";
  var types = (RG.palette && RG.palette.types) || {};
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};
  var nodeEls = {};
  var linkEls = {};
  var drag = null;
  var suppressClick = false;
  var pan = null;
  var pointerDown = false; // the focus a mouse press gives is not a selection: the click decides

  // ---- structure -------------------------------------------------------------------------------
  var inner = div("rg-inner");
  var svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "rg-links");
  svg.setAttribute("role", "group");
  svg.setAttribute("aria-label", "Links");
  var linkLayer = document.createElementNS(SVG_NS, "g");
  var temp = document.createElementNS(SVG_NS, "path");
  temp.setAttribute("class", "rg-wire-temp");
  svg.appendChild(linkLayer);
  svg.appendChild(temp);
  inner.appendChild(svg);
  canvas.appendChild(inner);
  var hint = document.createElement("p");
  hint.className = "rg-hint";
  hint.id = "rg-hint";
  hint.setAttribute("role", "status");
  hint.textContent = HINT;
  canvas.parentNode.insertBefore(hint, canvas.nextSibling);

  function div(cls, text) {
    var e = document.createElement("div");
    e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function span(cls, text, tag) {
    var e = document.createElement(tag || "span");
    e.className = cls;
    e.textContent = text;
    return e;
  }

  function say(text, bad) {
    hint.textContent = text;
    hint.classList.toggle("is-bad", !!bad);
  }

  function typeInfo(type) {
    return types[type] || { label: type, color: "#6b6361", kind: "calc", defaults: {} };
  }

  function linkInfo(type) {
    return linkTypes[type] || { label: type, color: "#6b6361" };
  }

  function findNode(graph, id) {
    for (var i = 0; i < graph.nodes.length; i += 1) if (graph.nodes[i].id === id) return graph.nodes[i];
    return null;
  }

  function cardinality(port) {
    return port.min + ".." + (port.max == null ? "*" : port.max);
  }

  function plural(n, word) {
    return n + " " + word + (n === 1 ? "" : "s");
  }

  // ---- what each node shows --------------------------------------------------------------------
  function flags(id) {
    var found = { errors: 0, notes: 0 };
    RG.state.problems.forEach(function (problem) {
      if ((problem.nodes || []).indexOf(id) === -1) return;
      if (problem.level === "error") found.errors += 1;
      else found.notes += 1;
    });
    return found;
  }

  function linksIn(graph) {
    var used = {};
    graph.links.forEach(function (link) {
      var key = link.to.node + "\n" + link.to.port;
      used[key] = (used[key] || 0) + 1;
    });
    return used;
  }

  function portButton(el, node, port, used) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "rg-port rg-port-" + port.dir;
    button.tabIndex = -1; // wiring is a mouse path; the keyboard connects from the pop-up
    button.dataset.node = node.id;
    button.dataset.port = port.id;
    button.dataset.dir = port.dir;
    button.dataset.type = port.type;
    button.style.setProperty("--c", linkInfo(port.type).color);
    var unmet = port.dir === "in" && (used[node.id + "\n" + port.id] || 0) < port.min;
    button.setAttribute("aria-label", port.label + ", " + (port.dir === "in" ? "input" : "output") + ", " +
      linkInfo(port.type).label.toLowerCase() + (port.dir === "in" ? ", takes " + cardinality(port) + " links" : ""));
    var dot = span("rg-dot", "");
    var label = span("rg-port-label", port.label);
    var card = span("rg-card" + (unmet ? " is-unmet" : ""), port.dir === "in" ? cardinality(port) : "");
    card.setAttribute("aria-hidden", "true");
    button.appendChild(dot);
    button.appendChild(label);
    if (port.shape === "row") {
      var rows = span("rg-rowmark", "per row");
      rows.title = "One value for each row of the list";
      button.appendChild(rows);
      button.setAttribute("aria-label", button.getAttribute("aria-label") + ", per row");
    }
    button.appendChild(card);
    el._dots[port.id] = dot;
    return button;
  }

  function build(el, node, ports, found, used, line) {
    var info = typeInfo(node.type);
    el.textContent = "";
    el._dots = {};
    el.style.setProperty("--c", info.color);
    var head = div("rg-node-head");
    head.appendChild(span("rg-node-title", node.label || info.label));
    var sub = info.label;
    if (found.errors) sub += " · " + plural(found.errors, "problem");
    else if (found.notes) sub += " · " + plural(found.notes, "note");
    var kind = div("rg-node-type");
    kind.appendChild(span("rg-node-kind", sub));
    if (line) kind.appendChild(span("rg-node-sum", line));
    head.appendChild(kind);
    el.appendChild(head);
    var ins = ports.filter(function (p) { return p.dir === "in"; });
    var outs = ports.filter(function (p) { return p.dir === "out"; });
    for (var i = 0; i < Math.max(ins.length, outs.length); i += 1) {
      var row = div("rg-port-row");
      row.appendChild(ins[i] ? portButton(el, node, ins[i], used) : div("rg-port-gap"));
      if (outs[i]) row.appendChild(portButton(el, node, outs[i], used));
      el.appendChild(row);
    }
    var problems = found.errors + found.notes;
    el._label = (node.label || info.label) + ", " + info.label + ", " + (line ? line + ", " : "") +
      (problems ? plural(problems, "problem") : "no problems");
    el.title = (node.label || info.label) + " · " + sub + (line ? " · " + line : "");
  }

  function fill(el, node, used) {
    var ports = RG.state.ports[node.id] || [];
    var found = flags(node.id);
    var line = RG.state.summaries[node.id] || "";
    var sign = JSON.stringify([node.label, node.type, line, ports, found, ports.map(function (p) {
      return used[node.id + "\n" + p.id] || 0;
    })]);
    if (el._sign !== sign) {
      el._sign = sign;
      build(el, node, ports, found, used, line);
    }
    el.className = "rg-node" + (found.errors ? " rg-invalid" : found.notes ? " rg-note" : "");
    el.classList.toggle("is-selected", el._on === true);
    if (!(drag && drag.moving && drag.id === node.id) && node.pos) {
      el.style.left = node.pos.x + "px";
      el.style.top = node.pos.y + "px";
    }
  }

  function makeNode(id) {
    var el = div("rg-node");
    el.id = "rg-node-" + id;
    el.setAttribute("role", "group");
    el.tabIndex = 0;
    el.dataset.rgKind = "node";
    el.dataset.rgId = id;
    return el;
  }

  // ---- links -----------------------------------------------------------------------------------
  function dotCenter(dot, base) {
    var r = dot.getBoundingClientRect();
    return { x: r.left + r.width / 2 - base.left, y: r.top + r.height / 2 - base.top };
  }

  function curve(a, b) {
    var dx = Math.max(40, Math.abs(b.x - a.x) / 2);
    return "M" + a.x + "," + a.y + " C" + (a.x + dx) + "," + a.y + " " + (b.x - dx) + "," + b.y + " " + b.x + "," + b.y;
  }

  function drawLinks() {
    var graph = RG.state.graph;
    var base = inner.getBoundingClientRect();
    var bad = {};
    RG.state.problems.forEach(function (p) {
      if (p.level === "error") (p.links || []).forEach(function (id) { bad[id] = true; });
    });
    var seen = {};
    graph.links.forEach(function (link) {
      var from = nodeEls[link.from.node];
      var to = nodeEls[link.to.node];
      var a = from && from._dots[link.from.port];
      var b = to && to._dots[link.to.port];
      if (!a || !b) return; // its port is not there (yet): the check explains it
      seen[link.id] = true;
      var g = linkEls[link.id];
      if (!g) {
        g = document.createElementNS(SVG_NS, "g");
        g.id = "rg-link-" + link.id;
        g.setAttribute("role", "button");
        g.setAttribute("tabindex", "0");
        g.dataset.rgKind = "link";
        g.dataset.rgId = link.id;
        g.appendChild(document.createElementNS(SVG_NS, "path")).setAttribute("class", "rg-link-hit");
        g.appendChild(document.createElementNS(SVG_NS, "path")).setAttribute("class", "rg-link-line");
        linkEls[link.id] = g;
        linkLayer.appendChild(g);
      }
      var d = curve(dotCenter(a, base), dotCenter(b, base));
      g.firstChild.setAttribute("d", d);
      g.lastChild.setAttribute("d", d);
      g.lastChild.setAttribute("stroke", linkInfo(link.type).color);
      g.setAttribute("class", "rg-link" + (bad[link.id] ? " is-invalid" : "") + (columnPort(link.from) ? " is-column" : ""));
      g.setAttribute("aria-label", "Link from " + nodeName(link.from.node) + " to " + nodeName(link.to.node));
    });
    Object.keys(linkEls).forEach(function (id) {
      if (seen[id]) return;
      linkEls[id].remove();
      delete linkEls[id];
    });
    applySelection();
  }

  // A wire out of a List's column carries one value per row: drawn dotted.
  function columnPort(end) {
    return (RG.state.ports[end.node] || []).some(function (p) { return p.id === end.port && p.shape === "row"; });
  }

  function nodeName(id) {
    var node = findNode(RG.state.graph, id);
    return node ? node.label || typeInfo(node.type).label : id;
  }

  // ---- render ----------------------------------------------------------------------------------
  function render() {
    var graph = RG.state.graph;
    var used = linksIn(graph);
    var seen = {};
    graph.nodes.forEach(function (node) {
      seen[node.id] = true;
      if (!nodeEls[node.id]) {
        nodeEls[node.id] = makeNode(node.id);
        inner.appendChild(nodeEls[node.id]);
      }
      fill(nodeEls[node.id], node, used);
    });
    Object.keys(nodeEls).forEach(function (id) {
      if (seen[id]) return;
      nodeEls[id].remove();
      delete nodeEls[id];
    });
    var w = 0;
    var h = 0;
    Object.keys(nodeEls).forEach(function (id) {
      var e = nodeEls[id];
      w = Math.max(w, e.offsetLeft + e.offsetWidth + MARGIN);
      h = Math.max(h, e.offsetTop + e.offsetHeight + MARGIN);
    });
    inner.style.width = w + "px";
    inner.style.height = h + "px";
    svg.setAttribute("width", w);
    svg.setAttribute("height", h);
    drawLinks();
  }

  function isSelected(kind, id) {
    return RG.state.selected.some(function (item) { return item.kind === kind && item.id === id; });
  }

  // A node is a group (aria-selected is not valid on one): aria-current and ", selected" in its name.
  // A link is a button: aria-pressed.
  function applySelection() {
    Object.keys(nodeEls).forEach(function (id) {
      var el = nodeEls[id];
      var on = isSelected("node", id);
      el._on = on;
      el.classList.toggle("is-selected", on);
      if (on) el.setAttribute("aria-current", "true");
      else el.removeAttribute("aria-current");
      el.setAttribute("aria-label", el._label + (on ? ", selected" : ""));
    });
    Object.keys(linkEls).forEach(function (id) {
      var on = isSelected("link", id);
      linkEls[id].classList.toggle("is-selected", on);
      linkEls[id].setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  // ---- placing nodes ---------------------------------------------------------------------------
  function estimate(node) {
    var ports = RG.state.ports[node.id] || [];
    var ins = ports.filter(function (p) { return p.dir === "in"; }).length;
    return HEAD_H + Math.max(ins, ports.length - ins, 1) * ROW_H + 8;
  }

  function boxOf(node) {
    var e = nodeEls[node.id];
    return { w: e ? e.offsetWidth : NODE_W, h: e ? e.offsetHeight : estimate(node) };
  }

  function freeSpot(graph, height) {
    var x0 = canvas.scrollLeft + 24;
    var y0 = canvas.scrollTop + 24;
    var cols = Math.max(1, Math.floor((canvas.clientWidth - 24) / (NODE_W + 30))); // only spots in view
    for (var r = 0; r < 40; r += 1) {
      for (var c = 0; c < cols; c += 1) {
        var x = x0 + c * (NODE_W + 30);
        var y = y0 + r * 110;
        var taken = graph.nodes.some(function (m) {
          if (!m.pos) return false;
          var box = boxOf(m);
          return x < m.pos.x + box.w + 10 && x + NODE_W + 10 > m.pos.x &&
            y < m.pos.y + box.h + 10 && y + height + 10 > m.pos.y;
        });
        if (!taken) return { x: x, y: y };
      }
    }
    return { x: x0, y: y0 };
  }

  // A layered layout for nodes that have no position yet, like GraphBuilder.layout: inputs on the
  // left, one column per step towards the Final score. Nodes that sit among placed ones take a free spot.
  function layout(graph) {
    var loose = graph.nodes.filter(function (n) { return !n.pos; });
    if (!loose.length) return false;
    if (loose.length < graph.nodes.length) {
      loose.forEach(function (n) { n.pos = freeSpot(graph, estimate(n)); });
      return true;
    }
    var depth = {};
    var visiting = {};
    var depthOf = function (id) {
      if (id in depth) return depth[id];
      if (visiting[id]) return 0; // a cycle: the check reports it
      visiting[id] = true;
      var feeders = graph.links.filter(function (l) { return l.to.node === id; });
      depth[id] = feeders.length ? 1 + Math.max.apply(null, feeders.map(function (l) { return depthOf(l.from.node); })) : 0;
      return depth[id];
    };
    // Inputs and constants as late as their first user allows, so a wire stays short.
    graph.nodes.forEach(function (n) { depthOf(n.id); });
    graph.nodes.slice().sort(function (a, b) { return depth[b.id] - depth[a.id]; }).forEach(function (n) {
      var users = graph.links.filter(function (l) { return l.from.node === n.id; });
      var fed = graph.links.some(function (l) { return l.to.node === n.id; });
      if (!fed && users.length) depth[n.id] = Math.min.apply(null, users.map(function (l) { return depth[l.to.node]; })) - 1;
    });
    var top = {};
    graph.nodes.forEach(function (n) {
      var d = depth[n.id];
      var y = top[d] || 0;
      n.pos = { x: d * LAYER_DX, y: y };
      top[d] = y + estimate(n) + GAP;
    });
    return true;
  }

  RG.addNode = function (type, at) {
    var spec = types[type];
    if (!spec) return "";
    var id = RG.newId(type);
    var node = {
      id: id,
      type: type,
      label: spec.label,
      settings: JSON.parse(JSON.stringify(spec.defaults || {})),
    };
    if (spec.kind === "input") node.binds = "";
    RG.state.ports[id] = JSON.parse(JSON.stringify(spec.ports || [])); // shown at once; the next check replaces them
    RG.update(function (graph) {
      node.pos = at || freeSpot(graph, HEAD_H + 3 * ROW_H + 8);
      graph.nodes.push(node);
    });
    RG.select("node", id);
    say("Added " + spec.label + ".");
    return id;
  };

  // ---- palette ---------------------------------------------------------------------------------
  function buildPalette() {
    var host = document.querySelector("[data-rg-palette]");
    if (!host) return;
    var groups = (RG.palette && RG.palette.groups) || [];
    var byGroup = {};
    Object.keys(types).forEach(function (type) {
      var group = types[type].group;
      if (!byGroup[group]) byGroup[group] = [];
      byGroup[group].push(type);
    });
    groups.forEach(function (group, index) {
      var box = div("rg-palette-group");
      box.setAttribute("role", "group");
      var title = span("rg-palette-title", group, "h3");
      title.id = "rg-palette-group-" + index;
      box.setAttribute("aria-labelledby", title.id);
      var items = div("rg-palette-items");
      byGroup[group].forEach(function (type) {
        var chip = document.createElement("button");
        chip.type = "button";
        chip.className = "btn btn-sm btn-outline-secondary rg-chip";
        chip.style.setProperty("--c", types[type].color);
        chip.title = types[type].blurb;
        chip.textContent = types[type].label;
        chip.addEventListener("click", function () { RG.addNode(type); });
        items.appendChild(chip);
      });
      box.appendChild(title);
      box.appendChild(items);
      host.appendChild(box);
    });
    var legend = document.createElement("ul");
    legend.className = "rg-legend list-unstyled";
    legend.setAttribute("aria-label", "Link types");
    Object.keys(linkTypes).forEach(function (type) {
      var item = document.createElement("li");
      var swatch = span("rg-swatch", "");
      swatch.style.background = linkTypes[type].color;
      swatch.setAttribute("aria-hidden", "true");
      item.appendChild(swatch);
      item.appendChild(document.createTextNode(linkTypes[type].label));
      legend.appendChild(item);
    });
    host.appendChild(legend);
  }

  // ---- dragging: a node (position only) and a wire ----------------------------------------------
  function relative(ev) {
    var base = inner.getBoundingClientRect();
    return { x: ev.clientX - base.left, y: ev.clientY - base.top };
  }

  function portInfo(button) {
    var d = button.dataset;
    return { node: d.node, port: d.port, dir: d.dir, type: d.type, el: button };
  }

  function dim(src) {
    Array.prototype.forEach.call(inner.querySelectorAll(".rg-port"), function (button) {
      if (button === src.el) return;
      var ok = button.dataset.dir !== src.dir && button.dataset.type === src.type && button.dataset.node !== src.node;
      button.classList.toggle("is-ok", ok);
      button.classList.toggle("is-dim", !ok);
    });
  }

  function undim() {
    Array.prototype.forEach.call(inner.querySelectorAll(".rg-port"), function (button) {
      button.classList.remove("is-ok", "is-dim");
    });
  }

  inner.addEventListener("pointerdown", function (ev) {
    suppressClick = false;
    if (ev.button !== 0 || ev.isPrimary === false) return;
    var port = ev.target.closest(".rg-port");
    var node = ev.target.closest(".rg-node");
    if (port) drag = { kind: "wire", src: portInfo(port), x: ev.clientX, y: ev.clientY, active: false };
    else if (node) {
      var found = findNode(RG.state.graph, node.dataset.rgId);
      if (found && found.pos) {
        drag = { kind: "move", id: found.id, el: node, x: ev.clientX, y: ev.clientY,
          ox: found.pos.x, oy: found.pos.y, active: false, moving: false };
      }
    }
  });

  document.addEventListener("pointermove", function (ev) {
    if (!drag) return;
    var dx = ev.clientX - drag.x;
    var dy = ev.clientY - drag.y;
    if (!drag.active) {
      if (Math.hypot(dx, dy) < DRAG_AFTER) return;
      drag.active = true;
      if (drag.kind === "wire") {
        dim(drag.src);
        say("Release on an input port to wire. Ringed ports take this kind of link.");
      }
    }
    if (drag.kind === "move") {
      drag.moving = true;
      drag.pos = { x: Math.max(0, Math.round(drag.ox + dx)), y: Math.max(0, Math.round(drag.oy + dy)) };
      drag.el.style.left = drag.pos.x + "px";
      drag.el.style.top = drag.pos.y + "px";
      drawLinks();
    } else {
      var base = inner.getBoundingClientRect();
      var a = dotCenter(drag.src.el.querySelector(".rg-dot"), base);
      var b = relative(ev);
      temp.setAttribute("d", drag.src.dir === "out" ? curve(a, b) : curve(b, a));
      temp.setAttribute("stroke", linkInfo(drag.src.type).color);
    }
  });

  document.addEventListener("pointerup", function (ev) {
    var d = drag;
    drag = null;
    if (!d || !d.active) return;
    suppressClick = true;
    if (d.kind === "move") {
      RG.update(function (graph) {
        var node = findNode(graph, d.id);
        if (node) node.pos = d.pos;
      });
      return;
    }
    temp.setAttribute("d", "");
    undim();
    var under = document.elementFromPoint(ev.clientX, ev.clientY);
    var target = under && under.closest(".rg-port");
    if (target && target !== d.src.el) connect(d.src, portInfo(target));
    else say(HINT);
  });

  document.addEventListener("pointercancel", function () {
    if (drag && drag.kind === "wire") {
      temp.setAttribute("d", "");
      undim();
    }
    if (drag && drag.kind === "move") render();
    drag = null;
  });

  // ---- panning: left button on the empty canvas, middle button anywhere -------------------------
  function onEmpty(target) {
    return target === canvas || target === inner || target === svg;
  }

  function onScrollbar(ev) {
    var box = canvas.getBoundingClientRect();
    var grip = box.right - ev.clientX < 16 && box.bottom - ev.clientY < 16; // the resize corner
    return grip || ev.clientX - box.left - canvas.clientLeft >= canvas.clientWidth ||
      ev.clientY - box.top - canvas.clientTop >= canvas.clientHeight;
  }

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
    suppressClick = false;
    var middle = ev.button === 1;
    if (ev.isPrimary === false || ev.pointerType === "touch") return; // a touch scrolls natively
    if (!middle && (ev.button !== 0 || !onEmpty(ev.target))) return;
    if (onScrollbar(ev)) return;
    pan = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, left: canvas.scrollLeft,
      top: canvas.scrollTop, active: false, middle: middle };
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
    canvas.scrollLeft = pan.left - dx;
    canvas.scrollTop = pan.top - dy;
  });

  canvas.addEventListener("pointerup", function (ev) {
    if (!pan || ev.pointerId !== pan.id) return;
    // A pan is not a click: it must not clear the selection. The middle button makes no click.
    if (pan.active && !pan.middle) suppressClick = true;
    endPan();
  });
  canvas.addEventListener("pointercancel", endPan);

  function connect(src, target) {
    var from = src.dir === "out" ? src : target;
    var to = from === src ? target : src;
    RG.post("connect", {
      from_node: from.node,
      from_port: from.port,
      to_node: to.node,
      to_port: to.port,
    }).then(function (result) {
      if (!result.ok) {
        say(result.reason || "That wire is not allowed.", true);
        return;
      }
      RG.update(function (graph) {
        graph.links.push({
          id: RG.newId("l"),
          type: from.type,
          from: { node: from.node, port: from.port },
          to: { node: to.node, port: to.port },
        });
      });
      say("Wired " + nodeName(from.node) + " to " + nodeName(to.node) + ".");
    }).catch(function (error) {
      say(error.message, true);
    });
  }

  // ---- click, keyboard and selection ----------------------------------------------------------
  function itemOf(target) {
    return target.closest ? target.closest("[data-rg-kind]") : null;
  }

  function nameOf(item) {
    if (item.kind === "node") return nodeName(item.id);
    var link = RG.state.graph.links.filter(function (l) { return l.id === item.id; })[0];
    return link ? "link from " + nodeName(link.from.node) + " to " + nodeName(link.to.node) : "link";
  }

  function announceSelection() {
    var chosen = RG.state.selected;
    say(!chosen.length ? "Nothing selected." : chosen.length === 1 ? "Selected " + nameOf(chosen[0]) + "." :
      "Selected " + chosen.length + " items.");
  }

  canvas.addEventListener("pointerdown", function () { pointerDown = true; }, true);
  // A press that ends without a pointerup (a touch taken over by scrolling) must not stay "down".
  ["pointerup", "pointercancel"].forEach(function (name) {
    document.addEventListener(name, function () {
      setTimeout(function () { pointerDown = false; }, 0);
    });
  });

  canvas.addEventListener("click", function (ev) {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    var more = ev.shiftKey || ev.ctrlKey || ev.metaKey;
    var item = itemOf(ev.target);
    if (item) RG.select(item.dataset.rgKind, item.dataset.rgId, more);
    else if (ev.target === canvas || ev.target === inner || ev.target === svg) {
      if (more) return;
      RG.select(null);
    } else return;
    announceSelection();
  });

  canvas.addEventListener("dblclick", function (ev) {
    var item = itemOf(ev.target);
    if (item) RG.open(item.dataset.rgKind, item.dataset.rgId);
  });

  canvas.addEventListener("keydown", function (ev) {
    var item = itemOf(ev.target);
    var gone = ev.key === "Delete" || ev.key === "Backspace";
    if (ev.target !== canvas && (!item || item !== ev.target)) return; // keys on a port button keep their own meaning
    if (!item && !gone) return;
    if (gone) {
      ev.preventDefault();
      var focused = item && { kind: item.dataset.rgKind, id: item.dataset.rgId };
      // The focused item is deleted alone unless it is part of the selection.
      remove(!focused || isSelected(focused.kind, focused.id) ? RG.state.selected.slice() : [focused]);
    } else if (ev.key === "Enter" || (ev.key === " " && item.dataset.rgKind === "link")) {
      ev.preventDefault();
      RG.open(item.dataset.rgKind, item.dataset.rgId);
    }
  });

  canvas.addEventListener("focusin", function (ev) {
    var item = itemOf(ev.target);
    if (pointerDown || !item || isSelected(item.dataset.rgKind, item.dataset.rgId)) return;
    RG.select(item.dataset.rgKind, item.dataset.rgId);
  });

  function remove(targets) {
    var graph = RG.state.graph;
    var nodes = {};
    var links = {};
    var kept = false; // the Final score stays: it is what every run is scored by
    targets.forEach(function (t) {
      var node = t.kind === "node" ? findNode(graph, t.id) : null;
      if (node && node.type === "final") kept = true;
      else (t.kind === "node" ? nodes : links)[t.id] = true;
    });
    var nodeCount = graph.nodes.filter(function (n) { return nodes[n.id]; }).length;
    var linkCount = graph.links.filter(function (l) {
      return links[l.id] || nodes[l.from.node] || nodes[l.to.node];
    }).length;
    if (!nodeCount && !linkCount) {
      if (kept) say(KEPT, true);
      return;
    }
    var name = nodeCount === 1 ? nodeName(Object.keys(nodes)[0]) : "";
    var gone = {
      nodes: JSON.parse(JSON.stringify(graph.nodes.filter(function (n) { return nodes[n.id]; }))),
      links: JSON.parse(JSON.stringify(graph.links.filter(function (l) {
        return links[l.id] || nodes[l.from.node] || nodes[l.to.node];
      }))),
    };
    RG.update(function (g) {
      g.nodes = g.nodes.filter(function (n) { return !nodes[n.id]; });
      g.links = g.links.filter(function (l) { return !links[l.id] && !nodes[l.from.node] && !nodes[l.to.node]; });
    });
    RG.select(null);
    canvas.focus();
    var parts = [];
    if (nodeCount) parts.push(name || plural(nodeCount, "node"));
    if (linkCount) parts.push(plural(linkCount, "link"));
    var text = "Removed " + parts.join(" and ") + ".";
    say(kept ? text + " " + KEPT + "." : text);
    if (window.rcjToast) {
      window.rcjToast(text, { level: "success", undo: function () {
        // Only what was removed comes back; edits made since stay.
        RG.update(function (g) {
          gone.nodes.forEach(function (n) { if (!findNode(g, n.id)) g.nodes.push(n); });
          gone.links.forEach(function (l) {
            var present = g.links.some(function (m) { return m.id === l.id; });
            if (!present && findNode(g, l.from.node) && findNode(g, l.to.node)) g.links.push(l);
          });
        });
        say("Put back.");
      } });
    }
  }

  // A node is as tall as its ports, which the stored positions do not know: push a node down below
  // the one it overlaps. Done once, as soon as the ports are known, and written to `pos` without
  // marking the draft changed (the content hash ignores `pos`).
  var separated = false;
  function separate() {
    var graph = RG.state.graph;
    if (separated || !graph.nodes.length || !Object.keys(RG.state.ports).length) return;
    separated = true;
    var placed = [];
    var moved = false;
    graph.nodes.filter(function (n) { return n.pos && nodeEls[n.id]; })
      .sort(function (a, b) { return a.pos.y - b.pos.y || a.pos.x - b.pos.x; })
      .forEach(function (n) {
        var w = nodeEls[n.id].offsetWidth;
        var h = nodeEls[n.id].offsetHeight;
        var again = true;
        while (again) {
          again = false;
          placed.forEach(function (p) {
            if (n.pos.x < p.x + p.w && n.pos.x + w > p.x && n.pos.y < p.y + p.h + GAP && n.pos.y + h + GAP > p.y) {
              n.pos.y = p.y + p.h + GAP;
              again = true;
              moved = true;
            }
          });
        }
        placed.push({ x: n.pos.x, y: n.pos.y, w: w, h: h });
      });
    if (!moved) return;
    document.getElementById("rg-graph").value = JSON.stringify(graph);
    render();
  }

  // ---- start ------------------------------------------------------------------------------------
  RG.on("change", render);
  RG.on("problems", function () { render(); separate(); });
  RG.on("select", applySelection);
  buildPalette();
  canvas.setAttribute("role", "group");
  render();
  if (layout(RG.state.graph)) RG.update(function () {}); // saves the positions and redraws
  separate();
})();
