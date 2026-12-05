// The rule graph editor's canvas and palette (templates/rescue/rule_set_editor.html). Draws the draft
// graph of window.RuleGraph (rule_graph_editor.js) as focusable HTML nodes over an SVG layer of links,
// adds nodes from the palette, drags nodes (only `pos` changes) and wires an output port to an input
// port. The server decides what may be wired (the `connect` action); the browser only dims ports of
// the wrong direction or type while dragging. What it adds on RuleGraph:
//   RuleGraph.addNode(type, at)  add a node of that palette type (defaults from the catalogue) at a
//                                free spot, select it and return its id; it opens no pop-up
// It calls RuleGraph.open(kind, id) when a node or link is clicked or gets Enter, and removes the
// selected node (with its links) or link on Delete. DOM it draws, inside [data-rg-canvas]:
//   .rg-node#rg-node-<id>     role=group, tabindex=0, data-rg-kind=node, data-rg-id; head .rg-node-head
//   .rg-port[data-node][data-port][data-dir][data-type]   button inside the node, with a .rg-dot
//   g.rg-link#rg-link-<id>    role=button, tabindex=0, data-rg-kind=link, data-rg-id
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
  var HINT = "Drag from an output port (right of a node) to an input port (left of another) to wire them. " +
    "Press Enter on a node or link to change it, Delete to remove it.";
  var types = (RG.palette && RG.palette.types) || {};
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};
  var nodeEls = {};
  var linkEls = {};
  var drag = null;
  var suppressClick = false;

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
    button.appendChild(card);
    el._dots[port.id] = dot;
    return button;
  }

  function build(el, node, ports, found, used) {
    var info = typeInfo(node.type);
    el.textContent = "";
    el._dots = {};
    el.style.setProperty("--c", info.color);
    var head = div("rg-node-head");
    head.appendChild(span("rg-node-title", node.label || info.label));
    var sub = info.label;
    if (found.errors) sub += " · " + plural(found.errors, "problem");
    else if (found.notes) sub += " · " + plural(found.notes, "note");
    head.appendChild(span("rg-node-type", sub));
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
    el.setAttribute("aria-label", (node.label || info.label) + ", " + info.label + ", " +
      (problems ? plural(problems, "problem") : "no problems"));
  }

  function fill(el, node, used) {
    var ports = RG.state.ports[node.id] || [];
    var found = flags(node.id);
    var sign = JSON.stringify([node.label, node.type, ports, found, ports.map(function (p) {
      return used[node.id + "\n" + p.id] || 0;
    })]);
    if (el._sign !== sign) {
      el._sign = sign;
      build(el, node, ports, found, used);
    }
    el.className = "rg-node" + (found.errors ? " rg-invalid" : found.notes ? " rg-note" : "");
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
      g.setAttribute("class", "rg-link" + (bad[link.id] ? " is-invalid" : ""));
      g.setAttribute("aria-label", "Link from " + nodeName(link.from.node) + " to " + nodeName(link.to.node));
    });
    Object.keys(linkEls).forEach(function (id) {
      if (seen[id]) return;
      linkEls[id].remove();
      delete linkEls[id];
    });
    applySelection();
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

  function applySelection() {
    var sel = RG.state.selection;
    Object.keys(nodeEls).forEach(function (id) { mark(nodeEls[id], sel.kind === "node" && sel.id === id); });
    Object.keys(linkEls).forEach(function (id) {
      var g = linkEls[id];
      var on = sel.kind === "link" && sel.id === id;
      mark(g, on);
      g.classList.toggle("is-selected", on);
    });
  }

  function mark(el, on) {
    el.classList.toggle("is-selected", on);
    if (on) el.setAttribute("aria-current", "true");
    else el.removeAttribute("aria-current");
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
    for (var r = 0; r < 40; r += 1) {
      for (var c = 0; c < 8; c += 1) {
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
    var top = {};
    graph.nodes.forEach(function (n) {
      var d = depthOf(n.id);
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
    var groups = [];
    var byGroup = {};
    Object.keys(types).forEach(function (type) {
      var group = types[type].group;
      if (!byGroup[group]) {
        byGroup[group] = [];
        groups.push(group);
      }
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

  canvas.addEventListener("click", function (ev) {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    var item = itemOf(ev.target);
    if (item) RG.open(item.dataset.rgKind, item.dataset.rgId);
    else if (ev.target === canvas || ev.target === inner || ev.target === svg) RG.select(null);
  });

  canvas.addEventListener("keydown", function (ev) {
    var item = itemOf(ev.target);
    if (!item || item !== ev.target) return; // keys on a port button keep their own meaning
    var kind = item.dataset.rgKind;
    var id = item.dataset.rgId;
    if (ev.key === "Enter" || (ev.key === " " && kind === "link")) {
      ev.preventDefault();
      RG.open(kind, id);
    } else if (ev.key === "Delete" || ev.key === "Backspace") {
      ev.preventDefault();
      remove(kind, id);
    }
  });

  canvas.addEventListener("focusin", function (ev) {
    var item = itemOf(ev.target);
    var sel = RG.state.selection;
    if (item && (sel.kind !== item.dataset.rgKind || sel.id !== item.dataset.rgId)) {
      RG.select(item.dataset.rgKind, item.dataset.rgId);
    }
  });

  function remove(kind, id) {
    var name = kind === "node" ? nodeName(id) : "";
    var before = RG.state.graph.links.length;
    RG.update(function (graph) {
      if (kind === "node") {
        graph.nodes = graph.nodes.filter(function (n) { return n.id !== id; });
        graph.links = graph.links.filter(function (l) { return l.from.node !== id && l.to.node !== id; });
      } else {
        graph.links = graph.links.filter(function (l) { return l.id !== id; });
      }
    });
    RG.select(null);
    canvas.focus();
    var gone = before - RG.state.graph.links.length;
    say(kind === "node"
      ? "Removed " + name + (gone ? " and " + plural(gone, "link") : "") + "."
      : "Removed the link.");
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
