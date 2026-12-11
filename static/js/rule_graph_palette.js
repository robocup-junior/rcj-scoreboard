// The rule graph editor's palette (templates/rescue/rule_set_editor.html): one button per node type, in
// the groups the server lists, and a legend of the link colours. A click (or Enter) on a button adds the node in
// the middle of what is in view at the nearest free spot (RuleGraph.addNode). A button can also be dragged
// onto the canvas: the node is centred on the drop point. Needs rule_graph_canvas.js and rule_graph_view.js.
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var canvas = document.querySelector("[data-rg-canvas]");
  var host = document.querySelector("[data-rg-palette]");
  if (!RG || !canvas || !host || !RG.view) return;

  var MIME = "application/x-rg-node-type";
  var types = (RG.palette && RG.palette.types) || {};
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  var groups = (RG.palette && RG.palette.groups) || [];
  var byGroup = {};
  Object.keys(types).forEach(function (type) {
    var group = types[type].group;
    if (!byGroup[group]) byGroup[group] = [];
    byGroup[group].push(type);
  });
  groups.forEach(function (group, index) {
    var box = el("div", "rg-palette-group");
    box.setAttribute("role", "group");
    var title = el("h3", "rg-palette-title", group);
    title.id = "rg-palette-group-" + index;
    box.setAttribute("aria-labelledby", title.id);
    var items = el("div", "rg-palette-items");
    byGroup[group].forEach(function (type) {
      var chip = el("button", "btn btn-sm btn-outline-secondary rg-chip", types[type].label);
      chip.type = "button";
      chip.draggable = true;
      chip.style.setProperty("--c", types[type].color);
      chip.title = types[type].blurb;
      chip.addEventListener("click", function () { RG.addNode(type); });
      chip.addEventListener("dragstart", function (ev) {
        ev.dataTransfer.setData(MIME, type);
        ev.dataTransfer.setData("text/plain", types[type].label);
        ev.dataTransfer.effectAllowed = "copy";
      });
      items.appendChild(chip);
    });
    box.appendChild(title);
    box.appendChild(items);
    host.appendChild(box);
  });

  var legend = el("ul", "rg-legend list-unstyled");
  legend.setAttribute("aria-label", "Link types");
  Object.keys(linkTypes).forEach(function (type) {
    var item = document.createElement("li");
    var swatch = el("span", "rg-swatch", "");
    swatch.style.background = linkTypes[type].color;
    swatch.setAttribute("aria-hidden", "true");
    item.appendChild(swatch);
    item.appendChild(document.createTextNode(linkTypes[type].label));
    legend.appendChild(item);
  });
  host.appendChild(legend);

  // ---- drop a button on the canvas ---------------------------------------------------------------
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
