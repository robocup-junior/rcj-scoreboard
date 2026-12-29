// The rule graph editor's canvas (templates/rescue/rule_set_editor.html). Draws the draft graph of
// window.RuleGraph (rule_graph_editor.js) as focusable HTML nodes over an SVG layer of links, inside the
// zoomable content layer of rule_graph_view.js, drags nodes (only `pos` changes; every selected node moves
// together) and wires an output port to an input port. Every pointer position is divided by the zoom.
// The server decides what may be wired (the `connect` action); the browser only dims ports of the wrong
// direction or type while dragging. What it adds on RuleGraph:
//   RuleGraph.addNode(type, centre)  add a node of that palette type (defaults from the catalogue), select it
//                                and return its id; it opens no pop-up. centre is a graph point to centre it on;
//                                without it the node goes one column right of the selected node, else to the
//                                nearest free spot to the middle of the view
//   RuleGraph.tidy()             put every node in its column (left to right), one undo step, then fit the view
//                                (the toolbar's [data-rg-tidy]); nothing is ever moved without being asked
//   RuleGraph.say(text, bad)     write to the live region beside the canvas
// A click selects a node or link (Shift/Ctrl/Cmd adds to the selection, a click on the empty canvas
// clears it). It calls RuleGraph.open(kind, id) on a double click or Enter, and removes the selection
// (a node with its links, never the Final score) on Delete or Backspace, with an Undo toast that puts
// back only what was removed. Panning, zooming, the rubber band, key moves, undo and duplicate are in
// rule_graph_view.js and rule_graph_select.js, the palette in rule_graph_palette.js. DOM it draws,
// inside the content layer of [data-rg-canvas]:
//   .rg-node#rg-node-<id>     role=group, tabindex=0, data-rg-kind=node, data-rg-id; aria-current when
//                             selected; head .rg-node-head
//   .rg-port[data-node][data-port][data-dir][data-type][data-kinds]   button inside the node, with a .rg-dot
//   g.rg-link#rg-link-<id>    role=button, tabindex=0, aria-pressed=selected, data-rg-kind=link, data-rg-id; a selected
//                             link has a button.rg-link-x (×) on it, just past its middle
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
  var DRAG_AFTER = RG.DRAG_AFTER;
  var findNode = RG.findNode;
  var SPREAD = 14; // how many 30 px steps away from the wanted spot a free one is looked for
  var KEPT = gettext("The final score node cannot be removed");
  var HINT = gettext("Drag from an output port (right of a node) to an input port (left of another) to wire them, or press C on a node (or the toolbar's Connect). " +
    "Click selects (Shift-click adds), double-click or Enter changes, Delete removes. Wheel zooms, drag on empty space pans, Shift-drag selects several.");
  var types = (RG.palette && RG.palette.types) || {};
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};
  var nodeEls = {};
  var linkEls = {};
  var drag = null;
  var suppressClick = false;
  var pointerDown = false; // the focus a mouse press gives is not a selection: the click decides
  var adding = false; // after Shift+Space: focus moves inside the canvas keep the selection, so more items can be added
  var SPOTS = [];
  for (var i = -SPREAD; i <= SPREAD; i += 1) for (var j = -SPREAD; j <= SPREAD; j += 1) SPOTS.push({ x: i * 30, y: j * 30 });
  SPOTS.sort(function (a, b) { return a.x * a.x + a.y * a.y - b.x * b.x - b.y * b.y; });

  // ---- structure -------------------------------------------------------------------------------
  var inner = RG.view.layer;
  var svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "rg-links");
  svg.setAttribute("role", "group");
  svg.setAttribute("aria-label", pgettext("rule graph", "Links"));
  var linkLayer = document.createElementNS(SVG_NS, "g");
  var temp = document.createElementNS(SVG_NS, "path");
  temp.setAttribute("class", "rg-wire-temp");
  svg.appendChild(linkLayer);
  svg.appendChild(temp);
  inner.appendChild(svg);
  RG.say = say;
  var hint = document.createElement("p");
  hint.className = "rg-hint";
  hint.id = "rg-hint";
  hint.setAttribute("role", "status");
  hint.textContent = HINT;
  canvas.parentNode.insertBefore(hint, canvas.nextSibling);

  var div = function (cls, text) { return window.rcj.el("div", cls, text); };
  var span = function (cls, text, tag) { return window.rcj.el(tag || "span", cls, text); };

  function say(text, bad) {
    hint.textContent = text;
    hint.classList.toggle("is-bad", !!bad);
  }

  function typeInfo(type) {
    return types[type] || { label: type, color: "#6b6361", kind: "calc", defaults: {} };
  }

  var linkInfo = RG.kinds.info;

  var LABEL_CHARS = 20;
  function shortLabel(text) {
    return text.length > LABEL_CHARS ? text.slice(0, LABEL_CHARS - 1).trimEnd() + "…" : text;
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

  // How many links each port holds (key "node\nport" for an input, ">node\nport" for an output), and under
  // "~" + key the kinds of those links.
  function linksIn(graph) {
    var used = {};
    var count = function (key, kind) {
      used[key] = (used[key] || 0) + 1;
      (used["~" + key] = used["~" + key] || {})[kind] = true;
    };
    graph.links.forEach(function (link) {
      var kind = RG.kinds.linkKind(link);
      count(link.to.node + "\n" + link.to.port, kind);
      count(">" + link.from.node + "\n" + link.from.port, kind);
    });
    return used;
  }

  // The kinds a port shows: those of its links, else those it can still take or give (the server limits them
  // to the kinds of the legend).
  function kindsOf(used, key, port) {
    var linked = Object.keys(used["~" + key] || {});
    var all = Object.keys(linkTypes);
    var kinds = linked.length ? linked : port.kinds && port.kinds.length ? port.kinds : [port.type];
    kinds = kinds.filter(function (kind) { return linkTypes[kind]; }); // the server sends only kinds of the legend
    if (!kinds.length) kinds = [port.type];
    return kinds.slice().sort(function (a, b) { return all.indexOf(a) - all.indexOf(b); });
  }

  // A round dot takes one link, a tall slot several (outputs too); hollow is empty, solid is linked; a plain
  // stem marks room for another link. An input that still needs a link also shows a warning sign.
  function portButton(el, node, port, used) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "rg-port rg-port-" + port.dir;
    button.tabIndex = -1; // wiring is a mouse path; the keyboard has the toolbar's Connect button
    button.dataset.node = node.id;
    button.dataset.port = port.id;
    button.dataset.dir = port.dir;
    button.dataset.type = port.type;
    button.dataset.kinds = (port.kinds && port.kinds.length ? port.kinds : [port.type]).join(" "); // what it can still take or give
    var key = (port.dir === "out" ? ">" : "") + node.id + "\n" + port.id;
    var count = used[key] || 0;
    var kinds = kindsOf(used, key, port);
    button.style.setProperty("--c", linkInfo(kinds[0]).color);
    var room = port.dir === "out" || port.max == null || count < port.max;
    var unmet = port.dir === "in" && count < port.min;
    button.classList.add(port.max === 1 ? "is-one" : "is-many");
    button.classList.toggle("is-linked", count > 0);
    button.classList.toggle("has-room", room);
    button.setAttribute("aria-label", portName(port, kinds, count, room, unmet));
    button.title = port.label + (port.hint ? ": " + port.hint : "");
    var dot = RG.kinds.dot(kinds, port.max !== 1, count > 0);
    button.appendChild(dot);
    button.appendChild(span("rg-port-label", shortLabel(port.label)));
    if (port.shape === "row") {
      var mark = span("rg-rowmark", gettext("per row"));
      mark.title = gettext("One value for each row of the list");
      button.appendChild(mark);
    }
    if (unmet) {
      var need = span("rg-need", "\u26A0\uFE0E");
      need.title = interpolate(
        ngettext("Needs %(count)s link at least", "Needs %(count)s links at least", port.min), { count: port.min }, true);
      button.appendChild(need);
    }
    if (room) button.appendChild(span("rg-stem", ""));
    el._dots[port.id] = dot;
    return button;
  }

  // What a screen reader says for a port: a list of short phrases.
  function portName(port, kinds, count, room, unmet) {
    var into = port.dir === "in";
    var says = [port.label, into ? pgettext("rule graph", "input") : pgettext("rule graph", "output")];
    if (count) says.push(RG.kinds.words(kinds, true));
    else says.push(interpolate(into ? gettext("takes %(kinds)s") : gettext("gives %(kinds)s"), { kinds: RG.kinds.words(kinds) }, true));
    if (into) {
      says.push(port.max == null
        ? interpolate(ngettext("%(count)s linked", "%(count)s linked", count), { count: count }, true)
        : interpolate(gettext("%(count)s of %(limit)s linked"), { count: count, limit: port.max }, true));
      if (!room) says.push(pgettext("rule graph", "full"));
      if (unmet) says.push(gettext("needs more"));
    }
    return says.join(", ");
  }

  // The row that opens and closes a group of folded ports: "Questions (6) >".
  function foldRow(node, folded) {
    var name = node.label || typeInfo(node.type).label;
    var button = document.createElement("button");
    button.type = "button";
    button.className = "rg-fold";
    button.dataset.rgFold = node.id;
    button.setAttribute("aria-expanded", node.open ? "true" : "false");
    button.textContent = interpolate(gettext("Questions (%(count)s)"), { count: folded.length }, true) + " " + (node.open ? "▾" : "▸");
    button.title = interpolate(node.open ? gettext("Hide the questions of %(name)s") : gettext("Show the questions of %(name)s"),
      { name: name }, true);
    return button;
  }

  function build(el, node, ports, found, used, line) {
    var info = typeInfo(node.type);
    el.textContent = "";
    el._dots = {};
    el.style.setProperty("--c", info.color);
    var head = div("rg-node-head");
    head.appendChild(span("rg-node-title", node.label || info.label));
    var sub = (RG.state.typeLines && RG.state.typeLines[node.id]) || info.label;
    if (found.errors) sub += " · " + RG.problems(found.errors);
    else if (found.notes) sub += " · " + interpolate(ngettext("%(count)s note", "%(count)s notes", found.notes), { count: found.notes }, true);
    var kind = div("rg-node-type");
    kind.appendChild(span("rg-node-kind", sub));
    if (line) kind.appendChild(span("rg-node-sum", line));
    head.appendChild(kind);
    el.appendChild(head);
    // Ports of a fold group (a rubric's questions) stay hidden until wired or the node is opened.
    var folded = ports.filter(function (p) { return p.fold; });
    var shown = ports.filter(function (p) {
      return !p.fold || node.open || (used[(p.dir === "in" ? "" : ">") + node.id + "\n" + p.id] || 0) > 0;
    });
    var ins = shown.filter(function (p) { return p.dir === "in"; });
    var outs = shown.filter(function (p) { return p.dir === "out"; });
    var fold = folded.length ? foldRow(node, folded) : null;
    var foldAt = outs.filter(function (p) { return !p.fold; }).length;
    for (var i = 0; i < Math.max(ins.length, outs.length); i += 1) {
      if (fold && i === foldAt) el.appendChild(fold);
      var row = div("rg-port-row");
      row.appendChild(ins[i] ? portButton(el, node, ins[i], used) : div("rg-port-gap"));
      if (outs[i]) row.appendChild(portButton(el, node, outs[i], used));
      el.appendChild(row);
    }
    if (fold && !fold.parentNode) el.appendChild(fold);
    var problems = found.errors + found.notes;
    el._label = (node.label || info.label) + ", " + info.label + ", " + (line ? line + ", " : "") +
      (problems ? RG.problems(problems) : gettext("no problems"));
    el.title = (node.label || info.label) + " · " + sub + (line ? " · " + line : "");
  }

  function fill(el, node, used) {
    var ports = RG.state.ports[node.id] || [];
    var found = flags(node.id);
    var line = RG.state.summaries[node.id] || "";
    var sign = JSON.stringify([node.label, node.type, node.open === true, line, (RG.state.typeLines || {})[node.id], ports, found, ports.map(function (p) {
      var key = (p.dir === "out" ? ">" : "") + node.id + "\n" + p.id;
      return (used[key] || 0) + Object.keys(used["~" + key] || {}).join();
    })]);
    if (el._sign !== sign) {
      el._sign = sign;
      build(el, node, ports, found, used, line);
    }
    el.className = "rg-node" + (found.errors ? " rg-invalid" : found.notes ? " rg-note" : "");
    el.classList.toggle("is-selected", el._on === true);
    if (!(drag && drag.moving && drag.origins[node.id]) && node.pos) {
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
    var k = RG.view.scale();
    return { x: (r.left + r.width / 2 - base.left) / k, y: (r.top + r.height / 2 - base.top) / k };
  }

  // A link runs straight for its first and last STRAIGHT px, longer than a stem (11 px): next to a node it is
  // level with its port and never crosses the stem below it.
  var STRAIGHT = 18;
  function curve(a, b) {
    var a2 = { x: a.x + STRAIGHT, y: a.y };
    var b2 = { x: b.x - STRAIGHT, y: b.y };
    var dx = Math.max(30, Math.abs(b2.x - a2.x) / 2);
    return "M" + a.x + "," + a.y + " L" + a2.x + "," + a2.y + " C" + (a2.x + dx) + "," + a2.y + " " + (b2.x - dx) + "," + b2.y +
      " " + b2.x + "," + b2.y + " L" + b.x + "," + b.y;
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
      var kind = RG.kinds.linkKind(link);
      var d = curve(dotCenter(a, base), dotCenter(b, base));
      g.firstChild.setAttribute("d", d);
      g.lastChild.setAttribute("d", d);
      g.lastChild.setAttribute("stroke", linkInfo(kind).color);
      g.setAttribute("class", "rg-link" + (bad[link.id] ? " is-invalid" : "") + (/_rows$/.test(kind) ? " is-rows" : ""));
      g.setAttribute("aria-label", linkText(gettext("Link from %(first)s to %(second)s"), link.from.node, link.to.node));
    });
    Object.keys(linkEls).forEach(function (id) {
      if (seen[id]) return;
      linkEls[id].remove();
      delete linkEls[id];
    });
    applySelection();
  }

  // ``text`` with the names of the two nodes a link joins.
  function linkText(text, from, to) {
    return interpolate(text, { first: nodeName(from), second: nodeName(to) }, true);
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
      el.setAttribute("aria-label", on ? interpolate(gettext("%(name)s, selected"), { name: el._label }, true) : el._label);
    });
    Object.keys(linkEls).forEach(function (id) {
      var on = isSelected("link", id);
      linkEls[id].classList.toggle("is-selected", on);
      linkEls[id].setAttribute("aria-pressed", on ? "true" : "false");
    });
    placeCrosses();
  }

  // A small × on each selected link removes it (Delete does too). It sits CROSS_AT px past the middle, so a
  // double-click on the middle (which opens the link) never lands on it.
  var CROSS_AT = 22;
  var CROSS_END = 24; // px the × keeps from either end of its link
  var CROSS_KEEP = 17; // the least it sits from the middle: its radius and half the click target
  var crosses = {};
  function placeCrosses() {
    Object.keys(crosses).forEach(function (id) {
      if (isSelected("link", id) && linkEls[id]) return;
      crosses[id].remove();
      delete crosses[id];
    });
    RG.state.selected.forEach(function (s) {
      if (s.kind !== "link" || !linkEls[s.id]) return;
      var b = crosses[s.id];
      if (!b) {
        b = document.createElement("button");
        b.type = "button";
        b.className = "rg-link-x";
        b.textContent = "\u00D7";
        b.tabIndex = -1; // the keyboard has Delete
        b.title = gettext("Remove this link");
        b.setAttribute("aria-label", gettext("Remove this link"));
        b.addEventListener("pointerdown", function (ev) { ev.stopPropagation(); });
        b.addEventListener("click", function (ev) {
          ev.stopPropagation();
          remove([{ kind: "link", id: s.id }]);
        });
        inner.appendChild(b);
        crosses[s.id] = b;
      }
      var path = linkEls[s.id].lastChild;
      var length = path.getTotalLength();
      // Past the middle, kept CROSS_END from the end of a short link, but never under the middle (where a double-click lands).
      var along = Math.max(Math.min(length / 2 + CROSS_AT, length - CROSS_END), length / 2 + CROSS_KEEP);
      var at = path.getPointAtLength(along);
      b.style.left = at.x + "px";
      b.style.top = at.y + "px";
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

  // The free spot nearest to `around` (the wanted top-left, in graph px) for a node of this height.
  function freeSpot(graph, height, around) {
    var ax = Math.max(0, Math.round(around.x));
    var ay = Math.max(0, Math.round(around.y));
    var boxes = graph.nodes.filter(function (m) { return m.pos; }).map(function (m) {
      var box = boxOf(m);
      return { x: m.pos.x, y: m.pos.y, w: box.w, h: box.h };
    });
    for (var s = 0; s < SPOTS.length; s += 1) {
      var x = ax + SPOTS[s].x;
      var y = ay + SPOTS[s].y;
      if (x < 0 || y < 0) continue;
      var taken = boxes.some(function (b) {
        return x < b.x + b.w + 10 && x + NODE_W + 10 > b.x && y < b.y + b.h + 10 && y + height + 10 > b.y;
      });
      if (!taken) return { x: x, y: y };
    }
    return { x: ax, y: ay };
  }

  // The column of each node: longest path from the inputs; an input (or constant) sits in the column just left of
  // its first user, so its wire stays short.
  function depths(graph) {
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
    graph.nodes.forEach(function (n) { depthOf(n.id); });
    graph.nodes.slice().sort(function (a, b) { return depth[b.id] - depth[a.id]; }).forEach(function (n) {
      var users = graph.links.filter(function (l) { return l.from.node === n.id; });
      var fed = graph.links.some(function (l) { return l.to.node === n.id; });
      if (!fed && users.length) depth[n.id] = Math.min.apply(null, users.map(function (l) { return depth[l.to.node]; })) - 1;
    });
    return depth;
  }

  // Columns left to right; inside a column the nodes keep their current order (by y, then x), so a second
  // pass over its own result changes nothing.
  function columns(graph, nodes, height) {
    var depth = depths(graph);
    var top = {};
    nodes.slice().sort(function (a, b) {
      var pa = a.pos || { x: 0, y: 0 };
      var pb = b.pos || { x: 0, y: 0 };
      return depth[a.id] - depth[b.id] || pa.y - pb.y || pa.x - pb.x || graph.nodes.indexOf(a) - graph.nodes.indexOf(b);
    }).forEach(function (n) {
      var d = depth[n.id];
      var y = top[d] || 0;
      n.pos = { x: d * LAYER_DX, y: y };
      top[d] = y + height(n) + GAP;
    });
  }

  // Positions for the nodes that have none. A graph with no positions at all is laid out in columns; nodes
  // that join a placed graph go by depth: one column right of the node that feeds them, else one left of the
  // node that uses them, at a free spot.
  function layout(graph) {
    var loose = graph.nodes.filter(function (n) { return !n.pos; });
    if (!loose.length) return false;
    if (loose.length === graph.nodes.length) {
      columns(graph, graph.nodes, estimate);
      return true;
    }
    var depth = depths(graph);
    loose.forEach(function (n) {
      var feeder = graph.links.map(function (l) { return l.to.node === n.id ? findNode(graph, l.from.node) : null; })
        .filter(function (m) { return m && m.pos; })[0];
      var user = graph.links.map(function (l) { return l.from.node === n.id ? findNode(graph, l.to.node) : null; })
        .filter(function (m) { return m && m.pos; })[0];
      var want = feeder ? { x: feeder.pos.x + LAYER_DX, y: feeder.pos.y }
        : user ? { x: user.pos.x - LAYER_DX, y: user.pos.y }
        : { x: depth[n.id] * LAYER_DX, y: 24 };
      n.pos = freeSpot(graph, estimate(n), want);
    });
    return true;
  }

  // Tidy up: every node into its column, one undo step, then the whole graph in view.
  RG.tidy = function () {
    var before = {};
    RG.state.graph.nodes.forEach(function (n) { if (n.pos) before[n.id] = { x: n.pos.x, y: n.pos.y }; });
    RG.history.moved(before);
    RG.update(function (graph) { columns(graph, graph.nodes, function (n) { return boxOf(n).h; }); });
    RG.view.fit(true);
    var total = RG.state.graph.nodes.length;
    say(interpolate(ngettext("Put %(count)s node in columns, left to right.", "Put %(count)s nodes in columns, left to right.", total),
      { count: total }, true));
  };

  RG.addNode = function (type, centre) {
    var spec = types[type];
    if (!spec) return "";
    var id = RG.newId(type);
    var node = {
      id: id,
      type: type,
      label: spec.name, // English: the name is stored in the graph
      settings: JSON.parse(JSON.stringify(spec.defaults || {})),
    };
    if (spec.kind === "input") node.binds = "";
    RG.state.ports[id] = JSON.parse(JSON.stringify(spec.ports || [])); // shown at once; the next check replaces them
    var height = estimate(node);
    RG.update(function (graph) {
      var c = centre || RG.view.centre();
      var want = { x: c.x - NODE_W / 2, y: c.y - height / 2 };
      var near = !centre && RG.state.selection.kind === "node" ? findNode(graph, RG.state.selection.id) : null;
      if (near && near.pos) want = { x: near.pos.x + LAYER_DX, y: near.pos.y }; // beside the selected node, one column right
      node.pos = centre ? { x: Math.max(0, Math.round(want.x)), y: Math.max(0, Math.round(want.y)) } : freeSpot(graph, height, want);
      graph.nodes.push(node);
    });
    RG.select("node", id);
    say(interpolate(gettext("Added %(name)s."), { name: spec.name }, true));
    return id;
  };

  // ---- dragging: a node (position only) and a wire ----------------------------------------------
  function relative(ev) {
    var base = inner.getBoundingClientRect();
    var k = RG.view.scale();
    return { x: (ev.clientX - base.left) / k, y: (ev.clientY - base.top) / k };
  }

  function portInfo(button) {
    var d = button.dataset;
    return { node: d.node, port: d.port, dir: d.dir, type: d.type, kinds: (d.kinds || d.type).split(" "), el: button };
  }

  function dim(src) {
    Array.prototype.forEach.call(inner.querySelectorAll(".rg-port"), function (button) {
      if (button === src.el) return;
      var shared = (button.dataset.kinds || button.dataset.type).split(" ").some(function (kind) { return src.kinds.indexOf(kind) !== -1; });
      var ok = button.dataset.dir !== src.dir && shared && button.dataset.node !== src.node &&
        button.classList.contains("has-room"); // a port of another kind, or a full one, fades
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
    if (ev.button !== 0 || ev.isPrimary === false || ev.target.closest(".rg-fold")) return;
    var port = ev.target.closest(".rg-port");
    var node = ev.target.closest(".rg-node");
    if (port) drag = { kind: "wire", src: portInfo(port), x: ev.clientX, y: ev.clientY, active: false };
    else if (node && ev.pointerType !== "touch") { // a one-finger drag on a node scrolls the page instead
      var found = findNode(RG.state.graph, node.dataset.rgId);
      if (!found || !found.pos) return;
      // A selected node takes the whole selection with it; an unselected one moves alone.
      var ids = isSelected("node", found.id) ? RG.state.selected.filter(function (s) { return s.kind === "node"; })
        .map(function (s) { return s.id; }) : [found.id];
      var origins = {};
      ids.forEach(function (id) {
        var n = findNode(RG.state.graph, id);
        if (n && n.pos) origins[id] = { x: n.pos.x, y: n.pos.y };
      });
      drag = { kind: "move", origins: origins, x: ev.clientX, y: ev.clientY, active: false, moving: false, delta: null };
    }
  });

  document.addEventListener("pointermove", function (ev) {
    if (!drag) return;
    var k = RG.view.scale();
    var dx = (ev.clientX - drag.x) / k;
    var dy = (ev.clientY - drag.y) / k;
    if (!drag.active && Math.hypot(dx * k, dy * k) < DRAG_AFTER) return;
    if (!drag.active) {
      drag.active = true;
      if (drag.kind === "wire") {
        dim(drag.src);
        say(gettext("Release on an input port to wire. Ringed ports take this kind of link."));
      }
    }
    if (drag.kind === "move") {
      drag.moving = true;
      // One delta for all of them, held back so the leftmost and topmost stay inside the graph's space.
      var ids = Object.keys(drag.origins);
      var least = { x: Infinity, y: Infinity };
      ids.forEach(function (id) {
        least.x = Math.min(least.x, drag.origins[id].x);
        least.y = Math.min(least.y, drag.origins[id].y);
      });
      drag.delta = { x: Math.round(Math.max(dx, -least.x)), y: Math.round(Math.max(dy, -least.y)) };
      ids.forEach(function (id) {
        nodeEls[id].style.left = drag.origins[id].x + drag.delta.x + "px";
        nodeEls[id].style.top = drag.origins[id].y + drag.delta.y + "px";
      });
      drawLinks();
    } else {
      var base = inner.getBoundingClientRect();
      var a = dotCenter(drag.src.el.querySelector(".rg-dot"), base);
      var b = relative(ev);
      temp.setAttribute("d", drag.src.dir === "out" ? curve(a, b) : curve(b, a));
      temp.setAttribute("stroke", drag.src.el.style.getPropertyValue("--c"));
    }
  });

  document.addEventListener("pointerup", function (ev) {
    var d = drag;
    drag = null;
    if (!d || !d.active) return;
    suppressClick = true;
    if (d.kind === "move") {
      var by = d.delta;
      if (!by || (!by.x && !by.y)) return;
      RG.history.moved(d.origins);
      RG.update(function (graph) {
        Object.keys(d.origins).forEach(function (id) {
          var node = findNode(graph, id);
          if (node) node.pos = { x: d.origins[id].x + by.x, y: d.origins[id].y + by.y };
        });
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
    var d = drag;
    drag = null;
    if (d && d.kind === "wire") {
      temp.setAttribute("d", "");
      undim();
    }
    if (d && d.kind === "move") render();
  });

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
        say(result.reason || gettext("That wire is not allowed."), true);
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
      say(linkText(gettext("Wired %(first)s to %(second)s."), from.node, to.node));
    }).catch(function (error) {
      say(error.message, true);
    });
  }

  // ---- click, keyboard and selection ----------------------------------------------------------
  function itemOf(target) {
    return target.closest ? target.closest("[data-rg-kind]") : null;
  }

  function selectedText(item) {
    if (item.kind === "node") return interpolate(gettext("Selected %(name)s."), { name: nodeName(item.id) }, true);
    var link = RG.state.graph.links.filter(function (l) { return l.id === item.id; })[0];
    return link ? linkText(gettext("Selected link from %(first)s to %(second)s."), link.from.node, link.to.node)
      : gettext("Selected link.");
  }

  function announceSelection() {
    var chosen = RG.state.selected;
    say(!chosen.length ? gettext("Nothing selected.") : chosen.length === 1 ? selectedText(chosen[0]) :
      interpolate(ngettext("Selected %(count)s item.", "Selected %(count)s items.", chosen.length), { count: chosen.length }, true));
  }

  canvas.addEventListener("pointerdown", function () { pointerDown = true; }, true);
  // A press that ends without a pointerup (a touch taken over by scrolling) must not stay "down".
  ["pointerup", "pointercancel"].forEach(function (name) {
    document.addEventListener(name, function () {
      setTimeout(function () { pointerDown = false; }, 0);
    });
  });

  // Folding is view state kept in the node (like its position); it is no change to the rules.
  function toggleFold(id) {
    RG.update(function (graph) {
      var node = findNode(graph, id);
      if (!node) return;
      if (node.open) delete node.open;
      else node.open = true;
    });
    var again = nodeEls[id] && nodeEls[id].querySelector(".rg-fold");
    if (again) again.focus({ preventScroll: true });
  }

  canvas.addEventListener("click", function (ev) {
    var fold = ev.target.closest && ev.target.closest(".rg-fold");
    if (fold) {
      toggleFold(fold.dataset.rgFold);
      return;
    }
    var swallowed = suppressClick || RG.view.swallowClick;
    suppressClick = false;
    RG.view.swallowClick = false;
    if (swallowed) return;
    adding = false;
    var more = ev.shiftKey || ev.ctrlKey || ev.metaKey;
    var item = itemOf(ev.target);
    if (item) RG.select(item.dataset.rgKind, item.dataset.rgId, more, "quiet");
    else if (RG.view.isEmpty(ev.target)) {
      if (more) return;
      RG.select(null);
    } else return;
    announceSelection();
  });

  canvas.addEventListener("dblclick", function (ev) {
    if (ev.target.closest(".rg-fold")) return;
    var item = itemOf(ev.target);
    if (item) RG.open(item.dataset.rgKind, item.dataset.rgId);
  });

  canvas.addEventListener("keydown", function (ev) {
    var item = itemOf(ev.target);
    var gone = ev.key === "Delete" || ev.key === "Backspace";
    if (ev.target !== canvas && (!item || item !== ev.target)) return; // keys on a port button keep their own meaning
    if (!item && !gone) return;
    if (item && item.dataset.rgKind === "node" && ev.key.toLowerCase() === "c" && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      ev.preventDefault(); // C on a focused node: its Connect pop-up
      RG.open("node", item.dataset.rgId, "", "connect");
      return;
    }
    if (gone) {
      adding = false;
      ev.preventDefault();
      var focused = item && { kind: item.dataset.rgKind, id: item.dataset.rgId };
      // The focused item is deleted alone unless it is part of the selection.
      remove(!focused || isSelected(focused.kind, focused.id) ? RG.state.selected.slice() : [focused]);
    } else if (ev.key === " " && ev.shiftKey) {
      // Tab already selected this item; the first press starts adding (it keeps it), later ones toggle.
      ev.preventDefault();
      var kind = item.dataset.rgKind;
      var id = item.dataset.rgId;
      var wasAdding = adding;
      adding = true;
      if (wasAdding || !isSelected(kind, id)) RG.select(kind, id, true, "quiet");
      item.focus({ preventScroll: true }); // setSelection focused another selected item: stay on this one
      announceSelection();
    } else if (ev.key === "Enter" || (ev.key === " " && item.dataset.rgKind === "link")) {
      adding = false;
      ev.preventDefault();
      RG.open(item.dataset.rgKind, item.dataset.rgId);
    }
  });

  // Adding ends when focus leaves the canvas (Tab between its items keeps it).
  canvas.addEventListener("focusout", function (ev) {
    if (!ev.relatedTarget || !canvas.contains(ev.relatedTarget)) adding = false;
  });

  // Tab walks the canvas item by item and selects each. Shift+Tab out of the canvas (to the toolbar, which
  // comes first) passes the items before the one it started from, so leaving puts the selection, and with it
  // the toolbar's Connect, back as it was when the walk started.
  var run = null; // {selected, back}: the selection when a Tab walk started, and its direction
  canvas.addEventListener("keydown", function (ev) {
    if (ev.key !== "Tab") { if (ev.key.length > 1 && /^(Shift|Control|Alt|Meta)$/.test(ev.key)) return; run = null; return; } // a modifier alone is part of Shift+Tab
    if (run && run.back === ev.shiftKey) return;
    var item = itemOf(ev.target);
    if (!item) { if (ev.target !== canvas) run = null; return; } // the canvas itself is a stop on the way out
    run = { selected: RG.state.selected.slice(), back: ev.shiftKey };
  }, true);
  document.addEventListener("pointerdown", function () { run = null; }, true); // a click anywhere ends the walk
  canvas.addEventListener("focusout", function (ev) {
    if (ev.relatedTarget && canvas.contains(ev.relatedTarget)) return; // still walking inside the canvas
    var started = run;
    run = null;
    if (!started || !started.back || !ev.relatedTarget) return;
    var back = started.selected.filter(function (s) { return s.kind === "link" ? !!linkEls[s.id] : !!findNode(RG.state.graph, s.id); });
    RG.setSelection(back, "nofocus"); // also when nothing was selected: the walk must leave nothing selected
  });

  canvas.addEventListener("focusin", function (ev) {
    var item = itemOf(ev.target);
    if (pointerDown || !item) return;
    var x = window.scrollX;
    var y = window.scrollY;
    var panned = RG.view.reveal(item); // Tab to a node out of view pans to it
    if (!adding && !isSelected(item.dataset.rgKind, item.dataset.rgId)) RG.select(item.dataset.rgKind, item.dataset.rgId);
    // After this handler the browser scrolls the page (smoothly) to where the node was before the view panned.
    // Undo that, then scroll the page only as far as the node, now in the canvas, needs.
    if (panned) requestAnimationFrame(function () {
      window.scrollTo({ left: x, top: y, behavior: "instant" });
      item.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    });
  });

  function isFinal(node) {
    var spec = (RG.palette.types || {})[node.type];
    return !!spec && spec.kind === "final";
  }

  // "Removed Sum and 2 links.": ``name`` is the node's when only one went.
  function removedText(name, nodeCount, linkCount) {
    var nodes = name || interpolate(ngettext("%(count)s node", "%(count)s nodes", nodeCount), { count: nodeCount }, true);
    var text = !linkCount ? gettext("Removed %(nodes)s.")
      : nodeCount ? ngettext("Removed %(nodes)s and %(count)s link.", "Removed %(nodes)s and %(count)s links.", linkCount)
      : ngettext("Removed %(count)s link.", "Removed %(count)s links.", linkCount);
    return interpolate(text, { nodes: nodes, count: linkCount }, true);
  }

  function remove(targets) {
    var graph = RG.state.graph;
    var nodes = {};
    var links = {};
    var kept = false; // the Final score stays: it is what every run is scored by
    targets.forEach(function (t) {
      var node = t.kind === "node" ? findNode(graph, t.id) : null;
      if (node && isFinal(node)) kept = true;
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
    var text = removedText(name, nodeCount, linkCount);
    say(kept ? text + " " + gettext("The final score node cannot be removed.") : text);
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
        say(gettext("Put back."));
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
    RG.view.settle();
  }

  // ---- start ------------------------------------------------------------------------------------
  var tidy = document.querySelector("[data-rg-tidy]");
  if (tidy) tidy.addEventListener("click", function () { RG.tidy(); });
  RG.on("change", render);
  RG.on("problems", function () { render(); separate(); });
  RG.on("select", applySelection);
  canvas.setAttribute("role", "group");
  render();
  if (layout(RG.state.graph)) RG.update(function () {}); // saves the positions and redraws
  RG.view.start();
  separate();
})();
