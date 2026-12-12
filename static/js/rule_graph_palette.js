// The rule graph editor's palette (templates/rule_graph/editor.html): in the toolbar above the canvas, one menu
// button per group of node types the server lists (`Input ▾`, `Numbers ▾`...); a group with one type is a plain
// button of that type. A menu is a popover under its button with a row per type: the name, with the type's
// colour on its left edge, and the blurb under it. A click (or Enter) on a row adds the node (RuleGraph.addNode)
// and closes the menu; a row can also be dragged onto the canvas: the node is centred on the drop point.
// Keyboard: Enter, Space or Down on a group button opens it with focus on the first row; Up/Down move between
// rows, Left/Right go to the neighbouring group, Esc closes and returns to the button. The legend of the link
// colours goes into [data-rg-legend] (the toolbar's info-tip). Hooks: [data-rg-palette] holds the buttons, each
// row is a button.rg-chip[data-type]. Needs rule_graph_canvas.js and rule_graph_view.js.
(function () {
  "use strict";
  var RG = window.RuleGraph;
  var canvas = document.querySelector("[data-rg-canvas]");
  var host = document.querySelector("[data-rg-palette]");
  if (!RG || !canvas || !host || !RG.view) return;

  var MIME = "application/x-rg-node-type";
  var types = (RG.palette && RG.palette.types) || {};
  var linkTypes = (RG.palette && RG.palette.linkTypes) || {};
  var buttons = []; // the group buttons, in order
  var single = []; // {button, type}: groups of one type, disabled while the graph holds that kind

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

  function startDrag(ev, type) {
    ev.dataTransfer.setData(MIME, type);
    ev.dataTransfer.setData("text/plain", types[type].label);
    ev.dataTransfer.effectAllowed = "copy";
  }

  var BUTTON = "btn btn-sm btn-outline-secondary";

  // ---- a group of one type: a plain button -------------------------------------------------------
  function addSingle(type) {
    var button = el("button", BUTTON + " rg-chip-single", types[type].label);
    button.type = "button";
    button.draggable = true;
    button.dataset.type = type;
    button.title = types[type].blurb;
    button.addEventListener("click", function () { RG.addNode(type); });
    button.addEventListener("dragstart", function (ev) { startDrag(ev, type); });
    host.appendChild(button);
    buttons.push(button);
    if (types[type].kind === "final") single.push({ button: button, type: type });
  }

  // ---- a group of several: a menu button and its popover -----------------------------------------
  function rowsOf(menu) {
    return Array.prototype.slice.call(menu.querySelectorAll(".rg-chip"));
  }

  function go(index, rowAt) {
    var target = buttons[index];
    if (!target || !target.menu) return;
    target.menu.showPopover(); // another auto popover closes
    var rows = rowsOf(target.menu);
    if (rows.length) rows[rowAt === "last" ? rows.length - 1 : 0].focus();
  }

  function addMenu(group, index) {
    var id = "rg-menu-" + index;
    var button = el("button", BUTTON + " rg-group-button");
    button.type = "button";
    button.setAttribute("popovertarget", id);
    button.setAttribute("aria-controls", id);
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-haspopup", "true");
    button.appendChild(document.createTextNode(group + " "));
    var caret = el("span", "", "\u25BE");
    caret.setAttribute("aria-hidden", "true");
    button.appendChild(caret);
    var menu = el("div", "rg-menu");
    menu.id = id;
    menu.setAttribute("popover", "auto");
    menu.setAttribute("role", "group");
    menu.setAttribute("aria-label", group);
    byGroup[group].forEach(function (type, i) {
      var row = el("button", "rg-chip");
      row.type = "button";
      row.draggable = true;
      row.dataset.type = type;
      row.style.setProperty("--c", types[type].color);
      var name = el("span", "rg-chip-name", types[type].label);
      var blurb = el("span", "rg-chip-blurb", types[type].blurb);
      name.id = id + "-n" + i;
      blurb.id = id + "-b" + i;
      row.setAttribute("aria-labelledby", name.id);
      row.setAttribute("aria-describedby", blurb.id);
      row.appendChild(name);
      row.appendChild(blurb);
      row.addEventListener("click", function () {
        menu.hidePopover(); // first: closing puts focus back on the button, adding then moves it to the node
        RG.addNode(type);
      });
      // The menu stays open while dragging, but lets the pointer through: the canvas under it is a drop target too.
      row.addEventListener("dragstart", function (ev) {
        startDrag(ev, type);
        setTimeout(function () { menu.classList.add("is-dragging"); }, 0);
      });
      row.addEventListener("dragend", function () {
        menu.classList.remove("is-dragging");
        menu.hidePopover();
      });
      menu.appendChild(row);
    });
    button.menu = menu;
    var at = buttons.length;
    buttons.push(button);
    button.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        go(at);
      } else if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
        ev.preventDefault();
        var next = buttons[at + (ev.key === "ArrowLeft" ? -1 : 1)];
        if (next) next.focus();
      }
    });
    menu.addEventListener("beforetoggle", function (ev) {
      if (ev.newState !== "open") return;
      var box = button.getBoundingClientRect(); // the popover sits in the top layer: place it under its button
      menu.style.left = Math.max(8, Math.min(box.left, document.documentElement.clientWidth - menu.offsetWidth - 8)) + "px";
      menu.style.top = box.bottom + 4 + "px";
    });
    menu.addEventListener("toggle", function (ev) {
      var open = ev.newState === "open";
      button.setAttribute("aria-expanded", open ? "true" : "false");
      if (!open) return;
      menu.style.left = Math.max(8, Math.min(button.getBoundingClientRect().left, document.documentElement.clientWidth - menu.offsetWidth - 8)) + "px";
      var rows = rowsOf(menu);
      if (rows.length && !menu.contains(document.activeElement)) rows[0].focus();
    });
    menu.addEventListener("keydown", function (ev) {
      var rows = rowsOf(menu);
      var current = rows.indexOf(document.activeElement);
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        var step = ev.key === "ArrowDown" ? 1 : -1;
        rows[(current + step + rows.length) % rows.length].focus();
      } else if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
        ev.preventDefault();
        var neighbour = at + (ev.key === "ArrowLeft" ? -1 : 1);
        if (buttons[neighbour] && buttons[neighbour].menu) go(neighbour);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        menu.hidePopover();
        button.focus();
      } else if (ev.key === "Home" || ev.key === "End") {
        ev.preventDefault();
        rows[ev.key === "Home" ? 0 : rows.length - 1].focus();
      }
    });
    menu.addEventListener("focusout", function (ev) {
      var to = ev.relatedTarget;
      if (to && !menu.contains(to) && to !== button) menu.hidePopover(); // Tab out of the last row
    });
    host.appendChild(button);
    host.appendChild(menu);
  }

  ((RG.palette && RG.palette.groups) || []).forEach(function (group, index) {
    if (!byGroup[group]) return;
    if (byGroup[group].length === 1) addSingle(byGroup[group][0]);
    else addMenu(group, index);
  });

  // A graph has exactly one Final score: its button waits until the node is gone.
  function syncSingles() {
    single.forEach(function (s) {
      var there = RG.state.graph.nodes.some(function (n) { return n.type === s.type; });
      s.button.disabled = there;
      s.button.title = there ? "The graph already has its " + types[s.type].label.toLowerCase() : types[s.type].blurb;
    });
  }
  syncSingles();
  RG.on("change", syncSingles);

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

  // ---- drop a row on the canvas ---------------------------------------------------------------------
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
