// The kinds of link and how a port shows them (templates/rule_graph/editor.html). A link is one of the kinds the
// server lists in RuleGraph.palette.linkTypes: Number, Yes / no, Numbers per row, Yes / no per row, Judges' scores;
// each has one color. A port shows the kinds it can still take (an input) or give (an output), one part per kind
// (the server works them out, RuleGraph.state.ports[node][i].kinds); once it has links it shows the kinds of its
// links. What it adds on RuleGraph:
//   RuleGraph.kinds.info(kind)       {label, color} of a kind
//   RuleGraph.kinds.linkKind(link)   the kind a link carries: its type, per row when it comes out of a column
//   RuleGraph.kinds.dot(kinds, many, solid)  the .rg-dot element of a port: a round dot (a tall slot when many), split
//                                    into one band per kind, a ring when hollow and filled when solid
//   RuleGraph.kinds.words(kinds, join)  "number or numbers per row"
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
    return linkTypes[kind] || { label: kind, color: "#6b6361" };
  }

  function carriesRows(end) {
    return RG.state.rowNodes.indexOf(end.node) !== -1 ||
      (RG.state.ports[end.node] || []).some(function (p) { return p.id === end.port && p.shape === "row"; });
  }

  function linkKind(link) {
    if (link.type === "scores") return "scores";
    return carriesRows(link.from) ? link.type + "_rows" : link.type;
  }

  function words(kinds, join) {
    return kinds.map(function (kind) { return info(kind).label.toLowerCase(); }).join(join || " or ");
  }

  function el(name, attrs) {
    var e = document.createElementNS(SVG_NS, name);
    Object.keys(attrs).forEach(function (key) { e.setAttribute(key, attrs[key]); });
    return e;
  }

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
