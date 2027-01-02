// The rule graph editor's palette (templates/rule_graph/editor.html): above the canvas, every kind of node the
// graph may hold, as buttons under a heading per group (the groups the server lists). Nothing is hidden behind a
// menu: Tab walks the buttons. A click (or Enter) adds the node (RuleGraph.addNode, which selects it and moves the
// focus to it); a button can also be dragged onto the canvas, and the node is centred on the drop point. The blurb
// of a kind is its tooltip and its accessible description. The Final score button waits while the graph has one.
// The legend of the link colours ends the palette. Hooks: [data-rg-palette]
// holds the groups, each button is button.rg-chip[data-type]. Next to each button is its info button (the
// .info-tip of docs/DESIGN.md): what the node is and does, its inputs and output, and a worked example
// where the node works on a table (the texts are the server's, core/rule_graph/node_help.py). RG.helpTip(type)
// builds the same box for the node pop-up (rule_graph_dialogs.js). Needs rule_graph_canvas.js and rule_graph_view.js.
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

  var el = window.rcj.el;

  function paragraph(title, text) {
    var p = el("p", "mb-2");
    p.appendChild(el("strong", "", title + ": "));
    p.appendChild(document.createTextNode(text));
    return p;
  }

  function exampleTable(example) {
    var wrap = el("div", "rg-example");
    wrap.appendChild(el("p", "mb-1", example.steps));
    var table = el("table", "table table-sm table-borderless mb-2");
    var head = el("tr", "");
    example.head.forEach(function (text) { head.appendChild(el("th", "", text)); });
    var thead = el("thead", ""); thead.appendChild(head); table.appendChild(thead);
    var tbody = el("tbody", "");
    example.rows.forEach(function (row, index) {
      var tr = el("tr", example.total && index === example.rows.length - 1 ? "fw-bold" : "");
      row.forEach(function (text) { tr.appendChild(el("td", "", text)); });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  var openTips = [];
  // The "i" button of a kind of node: a <details> (docs/DESIGN.md .info-tip) with the kind's help.
  RG.helpTip = function (type) {
    var help = types[type] && types[type].help;
    if (!help) return null;
    var label = interpolate(gettext("About %(name)s"), { name: types[type].label }, true);
    var tip = el("details", "info-tip");
    var summary = el("summary", "", "i");
    summary.setAttribute("aria-label", label);
    summary.title = label;
    var body = el("div", "info-tip-body rg-info");
    body.appendChild(el("strong", "", types[type].label));
    body.appendChild(el("p", "mb-2", help.what));
    body.appendChild(paragraph(pgettext("rule graph", "In"), help.inputs));
    body.appendChild(paragraph(pgettext("rule graph", "Out"), help.output));
    help.examples.forEach(function (example, index) {
      body.appendChild(el("strong", "", help.examples.length > 1
        ? interpolate(gettext("Example %(number)s"), { number: index + 1 }, true) : gettext("Example")));
      body.appendChild(exampleTable(example));
    });
    tip.appendChild(summary);
    tip.appendChild(body);
    tip.addEventListener("toggle", function () {
      if (!tip.open) return;
      openTips.forEach(function (other) { if (other !== tip) other.open = false; });
      openTips = openTips.filter(function (other) { return other.open; });
      openTips.push(tip);
      body.style.left = body.style.right = ""; // flip to the other side when it would leave the window
      if (body.getBoundingClientRect().right > window.innerWidth - 8) { body.style.left = "auto"; body.style.right = "0"; }
    });
    tip.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && tip.open) { tip.open = false; summary.focus(); ev.stopPropagation(); }
    });
    return tip;
  };

  var byGroup = {};
  Object.keys(types).forEach(function (type) {
    var group = types[type].group;
    if (!byGroup[group]) byGroup[group] = [];
    byGroup[group].push(type);
  });

  ((RG.palette && RG.palette.groups) || []).forEach(function (heading, index) {
    var group = heading.key;
    if (!byGroup[group]) return;
    var box = el("div", "rg-pgroup");
    box.setAttribute("role", "group");
    var title = el("h3", "rg-palette-title", heading.label);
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
      var box = el("span", "rg-chipbox");
      box.appendChild(button);
      var tip = RG.helpTip(type);
      if (tip) box.appendChild(tip);
      items.appendChild(box);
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
      f.button.title = !there ? types[f.type].blurb
        : f.type === "result" ? gettext("The graph already has its score") : gettext("The graph already has its final score");
    });
  }
  syncFinals();
  RG.on("change", syncFinals);

  // ---- the legend of the link colours --------------------------------------------------------------
  // At the bottom of the palette: the kinds of link this graph's catalogue can make (the server lists them).
  var legendBox = el("div", "rg-pgroup rg-legend-box", "");
  legendBox.appendChild(el("h3", "rg-palette-title", pgettext("rule graph", "Links")));
  var legend = el("ul", "rg-legend list-unstyled", "");
  legend.setAttribute("aria-label", gettext("Link colors"));
  Object.keys(linkTypes).forEach(function (type) {
    var item = document.createElement("li");
    var swatch = el("span", "rg-swatch" + (/_rows$/.test(type) ? " is-rows" : ""), "");
    swatch.style.setProperty("--c", linkTypes[type].color);
    swatch.setAttribute("aria-hidden", "true");
    item.appendChild(swatch);
    item.appendChild(document.createTextNode(linkTypes[type].label));
    legend.appendChild(item);
  });
  legendBox.appendChild(legend);
  host.appendChild(legendBox);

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
