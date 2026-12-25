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

  var el = rcj.el;

  function paragraph(title, text) {
    return el("p", { class: "mb-2" }, el("strong", null, title + ": "), text);
  }

  function exampleTable(example) {
    var cells = function (tag, row) { return row.map(function (text) { return el(tag, null, text); }); };
    return el("div", { class: "rg-example" },
      el("p", { class: "mb-1" }, example.steps),
      el("table", { class: "table table-sm table-borderless mb-2" },
        el("thead", null, el("tr", null, cells("th", example.head))),
        el("tbody", null, example.rows.map(function (row, index) {
          return el("tr", { class: example.total && index === example.rows.length - 1 ? "fw-bold" : null }, cells("td", row));
        }))));
  }

  var openTips = [];
  // The "i" button of a kind of node: a <details> (docs/DESIGN.md .info-tip) with the kind's help.
  RG.helpTip = function (type) {
    var help = types[type] && types[type].help;
    if (!help) return null;
    var label = "About " + types[type].label;
    var summary = el("summary", { "aria-label": label, title: label }, "i");
    var body = el("div", { class: "info-tip-body rg-info" },
      el("strong", null, types[type].label), el("p", { class: "mb-2" }, help.what),
      paragraph("In", help.inputs), paragraph("Out", help.output),
      help.examples.map(function (example, index) {
        return [el("strong", null, help.examples.length > 1 ? "Example " + (index + 1) : "Example"), exampleTable(example)];
      }).flat());
    var tip = el("details", { class: "info-tip" }, summary, body);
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

  ((RG.palette && RG.palette.groups) || []).forEach(function (group, index) {
    if (!byGroup[group]) return;
    var titleId = "rg-palette-group-" + index;
    var items = el("div", { class: "rg-palette-items" });
    byGroup[group].forEach(function (type) {
      var blurbId = "rg-blurb-" + type;
      var button = el("button", {
        type: "button", class: "btn btn-sm btn-outline-secondary rg-chip", draggable: "true", "data-type": type,
        title: types[type].blurb, "aria-describedby": blurbId, onclick: function () { RG.addNode(type); },
      }, types[type].label);
      button.style.setProperty("--c", types[type].color);
      button.addEventListener("dragstart", function (ev) {
        ev.dataTransfer.setData(MIME, type);
        ev.dataTransfer.setData("text/plain", types[type].label);
        ev.dataTransfer.effectAllowed = "copy";
      });
      items.append(
        el("span", { class: "rg-chipbox" }, button, RG.helpTip(type)),
        el("span", { class: "visually-hidden", id: blurbId }, types[type].blurb));
      if (types[type].kind === "final") finals.push({ button: button, type: type });
    });
    host.appendChild(el("div", { class: "rg-pgroup", role: "group", "aria-labelledby": titleId },
      el("h3", { class: "rg-palette-title", id: titleId }, group), items));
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
  // At the bottom of the palette: the kinds of link this graph's catalogue can make (the server lists them).
  host.appendChild(el("div", { class: "rg-pgroup rg-legend-box" },
    el("h3", { class: "rg-palette-title" }, "Links"),
    el("ul", { class: "rg-legend list-unstyled", "aria-label": "Link colors" }, Object.keys(linkTypes).map(function (type) {
      return el("li", null,
        el("span", { class: "rg-swatch" + (/_rows$/.test(type) ? " is-rows" : ""), style: "--c: " + linkTypes[type].color, "aria-hidden": "true" }),
        linkTypes[type].label);
    }))));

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
