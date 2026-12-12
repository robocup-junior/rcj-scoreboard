// The rule graph editor's palette (templates/rule_graph/editor.html): above the canvas, every kind of node the
// graph may hold, as buttons under a heading per group (the groups the server lists). Nothing is hidden behind a
// menu: Tab walks the buttons. A click (or Enter) adds the node (RuleGraph.addNode, which selects it and moves the
// focus to it); a button can also be dragged onto the canvas, and the node is centred on the drop point. The blurb
// of a kind is its tooltip and its accessible description. The Final score button waits while the graph has one.
// The legend of the link colours goes into [data-rg-legend] (the toolbar's info-tip). Hooks: [data-rg-palette]
// holds the groups, each button is button.rg-chip[data-type]. Needs rule_graph_canvas.js and rule_graph_view.js.
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var canvas = document.querySelector("[data-rg-canvas]");
  var host = document.querySelector("[data-rg-palette]");
  if (!RG || !canvas || !host || !RG.view) return;

  var MIME = "application/x-rg-node-type";
  var types = (RG.palette && RG.palette.types) || {};
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};
  var finals = []; // {button, type}: kinds a graph holds exactly one of

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  var byGroup = {};
  Object.keys(types).forEach(function (type) {
    var group = types[type].group;
    if (!byGroup[group]) byGroup[group] = [];
    byGroup[group].push(type);
  });

  ((RG.palette && RG.palette.groups) || []).forEach(function (group, index) {
    if (!byGroup[group]) return;
    var box = el("div", "rg-pgroup");
    box.setAttribute("role", "group");
    var title = el("h3", "rg-palette-title", group);
    title.id = "rg-palette-group-" + index;
    box.setAttribute("aria-labelledby", title.id);
    var items = el("div", "rg-palette-items");
    byGroup[group].forEach(function (type) {
      var button = el("button", "btn btn-sm btn-outline-secondary rg-chip", types[type].label);
      button.type = "button";
      button.draggable = true;
      button.dataset.type = type;
      button.style.setProperty("--c", types[type].color);
      button.title = types[type].blurb;
      var blurb = el("span", "visually-hidden", types[type].blurb);
      blurb.id = "rg-blurb-" + type;
      button.setAttribute("aria-describedby", blurb.id);
      button.addEventListener("click", function () { RG.addNode(type); });
      button.addEventListener("dragstart", function (ev) {
        ev.dataTransfer.setData(MIME, type);
        ev.dataTransfer.setData("text/plain", types[type].label);
        ev.dataTransfer.effectAllowed = "copy";
      });
      items.appendChild(button);
      items.appendChild(blurb);
      if (types[type].kind === "final") finals.push({ button: button, type: type });
    });
    box.appendChild(title);
    box.appendChild(items);
    host.appendChild(box);
  });

  // A graph has exactly one Final score: its button waits until the node is gone.
  function syncFinals() {
    finals.forEach(function (f) {
      var there = RG.state.graph.nodes.some(function (n) { return n.type === f.type; });
      f.button.disabled = there;
      f.button.title = there ? "The graph already has its " + types[f.type].label.toLowerCase() : types[f.type].blurb;
    });
  }
  syncFinals();
  RG.on("change", syncFinals);

  // ---- the legend of the link colours --------------------------------------------------------------
  var legend = document.querySelector("[data-rg-legend]");
  if (legend) {
    Object.keys(linkTypes).forEach(function (type) {
      var item = document.createElement("li");
      var swatch = el("span", "rg-swatch", "");
      swatch.style.background = linkTypes[type].color;
      swatch.setAttribute("aria-hidden", "true");
      item.appendChild(swatch);
      item.appendChild(document.createTextNode(linkTypes[type].label));
      legend.appendChild(item);
    });
  }

  // ---- drop a button on the canvas ------------------------------------------------------------------
  canvas.addEventListener("dragover", function (ev) {
    if (Array.prototype.indexOf.call(ev.dataTransfer.types, MIME) === -1) return;
    ev.preventDefault(); // this is a drop target for palette buttons only
    ev.dataTransfer.dropEffect = "copy";
  });

  canvas.addEventListener("drop", function (ev) {
    var type = ev.dataTransfer.getData(MIME);
    if (!type || !types[type]) return;
    ev.preventDefault();
    RG.addNode(type, RG.view.toGraph(ev.clientX, ev.clientY));
  });
})();
