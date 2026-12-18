/* The judge screen designer, Conditions tab: the rules of the Yes/No questions drawn as a graph
 * (block answer -> is Yes / is No -> action -> target) with the look of the rule graph editor
 * (rule_graph.css), a lean own canvas (pan, drag a node, wire a round port to the next one, click a line
 * and Delete) and the inspector (designer_cond_inspector.js). Mounted by the shell:
 * `D.Conditions.mount(el, api)` returns `{render(), destroy()}`. The graph is a view over
 * `api.controls()` (designer_graph.js): a complete chain is written to the controls through
 * `api.commit`; an incomplete one lives in this session only and is listed as a To do. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var U = D.BlocksUI, Gr = D.Graph, I = D.CondInspector;
  var esc = U.esc;
  var COLOR = { src: "var(--accent)", cond: "#8a5a00", act: "#15803d", tgt: "#5c5250" };
  var PORTS = {
    src: [null, "answer"], cond: ["answer", "then"], act: ["when", "on"], tgt: ["value", null],
  };
  var HINT = "Drag from a round port on the right of a node to a port on the left of the next one. Click a line to select it, then press Delete.";
  var active = null;

  function palette() {
    function chip(type, label, extra) {
      return '<button type="button" class="btn btn-sm rg-chip" style="--c:' + COLOR[type] + '" data-act="add-node" data-type="' + type + '" ' + (extra || "") + ">+ " + label + "</button>";
    }
    function box(title, items) { return '<div class="rg-pgroup"><div class="rg-palette-title">' + title + '</div><div class="rg-palette-items">' + items + "</div></div>"; }
    return box("Blocks", chip("src", "Block answer")) + box("Conditions", chip("cond", "is Yes", 'data-is="yes"') + chip("cond", "is No", 'data-is="no"'))
      + box("Actions", chip("act", "Advance", 'data-op="advance"') + chip("act", "Raise to at least N", 'data-op="at_least"') + chip("act", "Set to N", 'data-op="set"') + chip("act", "Add N", 'data-op="add"'))
      + box("Targets", chip("tgt", "Target"));
  }

  function mount(el, api) {
    var G = null, pos = {}, linkSel = null, pan = { x: 10, y: 10 }, drag = null;
    var completing = false, pal, canvas, inner, svg, nodesBox, lxBox, hint, todoBox, insp, built = false;

    function ctx() { return { api: api, doc: api.doc(), controls: api.controls(), data: api.data() }; }
    function selNode() { var s = api.sel(); return s && s.t === "node" ? s.id : null; }

    // --- drawing -----------------------------------------------------------------------------------

    function port(dir, label, id) {
      return '<span class="rg-port rg-port-' + dir + '" data-port="' + dir + '" data-n="' + esc(id) + '"><i class="rg-dot"></i><span class="rg-port-label">' + label + "</span></span>";
    }

    function nodeHtml(c, n, bad) {
      var p = PORTS[n.type], sub = "", t, b, r;
      if (n.type === "act" && n.op !== "advance") sub = '<span class="pill warn">Changes scores</span>';
      if (n.type === "src" && (r = Gr.resolve(c, n)) && r.pending) sub = '<span class="jd-hint">Not a question yet</span>';
      if (n.type === "src" && r && r.cid && Gr.keptText(c, r.cid).length) sub += '<span class="jd-hint">Kept as saved: ' + Gr.keptText(c, r.cid).length + " rule(s), see the inspector</span>";
      if (n.type === "tgt" && (t = Gr.targetOf(c, n))) {
        b = Gr.blockFor(c, t);
        sub = '<span class="jd-hint">' + (t.round ? "of this stretch" : "this run") + (b ? " · block " + esc(b.label) : "") + "</span>";
      }
      var ports = '<div class="rg-port-row">' + (p[0] ? port("in", p[0], n.id) : '<span class="rg-port-gap"></span>') + '<span class="rg-port-gap"></span>'
        + (p[1] && !(n.type === "act" && n.op === "advance") ? port("out", p[1], n.id) : "") + "</div>";
      return '<div class="rg-node cg-' + n.type + '' + (selNode() === n.id ? " is-selected" : "") + (bad ? " rg-note" : "") + '" data-n="' + esc(n.id) + '" data-f="node" data-id="' + esc(n.id) + '" tabindex="0" role="group" aria-label="' + esc(I.KIND[n.type] + ": " + Gr.title(c, G, n)) + '" style="--c:' + COLOR[n.type] + ";left:" + n.x + "px;top:" + n.y + 'px">'
        + '<div class="rg-node-head" data-nh title="' + esc(Gr.title(c, G, n)) + '"><div class="rg-node-title">' + esc(Gr.title(c, G, n)) + '</div><div class="rg-node-type"><span class="rg-node-kind">' + I.KIND[n.type] + "</span></div></div>"
        + ports + (sub ? '<div class="cg-sub">' + sub + "</div>" : "") + "</div>";
    }

    function nodeEl(id) {
      return Array.prototype.filter.call(nodesBox.children, function (n) { return n.dataset.n === id; })[0] || null;
    }

    // The centre of a node's port, in the canvas's own coordinates (the pan cancels out).
    function dotPos(id, dir) {
      var n = nodeEl(id), d = n && n.querySelector(".rg-port-" + dir + " .rg-dot"), r = inner.getBoundingClientRect(), b;
      if (!d) return null;
      b = d.getBoundingClientRect();
      return { x: b.left + b.width / 2 - r.left, y: b.top + b.height / 2 - r.top };
    }

    function linkPath(a, b) {
      var dx = Math.max(50, Math.abs(b.x - a.x) / 2);
      return "M" + a.x + " " + a.y + " C" + (a.x + dx) + " " + a.y + "," + (b.x - dx) + " " + b.y + "," + b.x + " " + b.y;
    }

    function drawLinks() {
      var h = "", x = "";
      G.links.forEach(function (l) {
        var a = dotPos(l.from, "out"), b = dotPos(l.to, "in"), key = l.from + ">" + l.to, sel = linkSel === key, d, f;
        if (!a || !b) return;
        d = linkPath(a, b);
        f = Gr.node(G, l.from);
        h += '<g class="rg-link' + (sel ? " is-selected" : "") + '" data-l="' + esc(key) + '"><path class="rg-link-line" d="' + d + '" stroke="' + COLOR[f.type] + '"/><path class="rg-link-hit" d="' + d + '"/></g>';
        if (sel) x += '<button type="button" class="rg-link-x" style="left:' + (a.x + b.x) / 2 + "px;top:" + (a.y + b.y) / 2 + 'px" data-act="unlink" data-from="' + esc(l.from) + '" data-to="' + esc(l.to) + '" aria-label="Delete this link">✕</button>';
      });
      svg.innerHTML = h + '<path class="rg-wire-temp" d="" stroke="#8b8280" style="display:none"/>';
      lxBox.innerHTML = x;
    }

    function todos() { return Gr.todos(ctx(), G || Gr.build(ctx(), pos)); }

    // Bring the graph up to the controls (built, or built again when they changed under it) and write
    // the chains that became complete without a graph edit. Also called by the Blocks tab, whose
    // changes (a block moved into a group repeated per stretch) can complete a chain.
    function reconcile() {
      var c = ctx(), add;
      if (!G) G = Gr.build(c, pos);
      else if (G.sig !== Gr.sigOf(c)) G = Gr.rebuild(c, G, pos);
      Gr.heal(c, G);
      if (completing || api.readonly() || !Object.keys(add = Gr.missing(c, Gr.desired(c, G))).length) return;
      completing = true;
      api.commit("Complete a condition", function () { Gr.writeMissing(ctx(), G, add); });
      completing = false;
    }

    function render() {
      var c = ctx(), bad = {};
      if (!built) {
        built = true;
        el.classList.add("cg");
        el.innerHTML = '<div class="cg-main"><div class="rg-palette cg-pal"></div>'
          + '<div class="rg-canvas cg-canvas" aria-label="Conditions graph"><div class="rg-view"><div class="rg-inner"><svg class="rg-links" width="1" height="1"></svg><div class="cg-nodes"></div><div class="cg-lx"></div></div></div></div>'
          + '<p class="rg-hint" role="status"></p><div class="panel"><div class="panel-head"><div class="panel-title">Checks about conditions</div></div><div class="panel-body cg-todos"></div></div></div>'
          + '<aside class="cg-insp panel" aria-label="Condition inspector"><div class="panel-body"></div></aside>';
        pal = el.querySelector(".cg-pal");
        canvas = el.querySelector(".cg-canvas");
        inner = el.querySelector(".rg-inner");
        svg = el.querySelector(".rg-links");
        nodesBox = el.querySelector(".cg-nodes");
        lxBox = el.querySelector(".cg-lx");
        hint = el.querySelector(".rg-hint");
        todoBox = el.querySelector(".cg-todos");
        insp = el.querySelector(".cg-insp .panel-body");
        pal.innerHTML = palette();
        hint.textContent = HINT;
      }
      reconcile();
      Gr.chains(c, G).forEach(function (k) { if (!k.row) bad[k.act.id] = true; });
      pal.querySelectorAll("button").forEach(function (b) { b.disabled = api.readonly(); });
      inner.style.transform = "translate(" + pan.x + "px," + pan.y + "px)";
      U.paint(nodesBox, G.nodes.map(function (n) { return nodeHtml(c, n, bad[n.id]); }).join(""));
      drawLinks();
      U.paint(todoBox, U.checks(Gr.todos(c, G), "Every condition is complete."));
      U.paint(insp, '<fieldset class="jd-fields"' + (api.readonly() ? " disabled" : "") + ">" + I.html(c, G, api.sel(), linkSel) + "</fieldset>");
    }

    // --- changes -----------------------------------------------------------------------------------

    // Change the graph; the rules of the questions it alters are written through `api.commit` (one
    // step of Undo). A change that only touches the session's incomplete chains writes nothing.
    function edit(label, mutate, key) {
      var c = ctx(), before = Gr.desired(c, G), now, keys;
      mutate();
      now = Gr.desired(c, G);
      keys = Gr.changedKeys(before, now);
      if (keys.length) api.commit(label, function () { Gr.write(ctx(), G, keys, now); }, key);
      render();
    }

    function selectNode(id) { linkSel = null; api.select({ t: "node", id: id }); render(); }
    function clearSel() { if (!linkSel && !selNode()) return; linkSel = null; api.select(null); render(); }

    function title(id) { return Gr.title(ctx(), G, Gr.node(G, id)); }

    function connect(a, b) {
      var f = Gr.node(G, a), t = Gr.node(G, b);
      if (!f || !t) return;
      if (Gr.NEXT[f.type] !== t.type) {
        hint.textContent = { src: "A block answer connects to a condition.", cond: "A condition connects to an action.", act: "An action connects to a target.", tgt: "A target has nothing to connect to." }[f.type];
        hint.classList.add("is-bad");
        return;
      }
      hint.textContent = HINT;
      hint.classList.remove("is-bad");
      edit("Connect “" + title(a) + "” to “" + title(b) + "”", function () { Gr.connect(G, a, b); });
      api.say("Connected " + title(a) + " to " + title(b));
    }

    function addNode(a) {
      var c = ctx(), type = a.dataset.type, sel = selNode() && Gr.node(G, selNode()), n;
      n = Gr.addNode(c, G, type, { is: a.dataset.is === "yes", op: a.dataset.op });
      if (sel && Gr.NEXT[sel.type] === type) edit("Add “" + Gr.title(c, G, n) + "”", function () { Gr.connect(G, sel.id, n.id); });
      selectNode(n.id);
      api.say("Added " + I.KIND[type].toLowerCase() + " " + Gr.title(c, G, n));
    }

    function deleteNode(id) {
      var name = title(id);
      edit("Delete node “" + name + "”", function () { Gr.removeNode(G, id); });
      if (selNode() === id) api.select(null);
      api.say("Deleted " + name);
      render();
    }

    function unlink(a, b) {
      var name = title(a) + " to " + title(b);
      edit("Delete the link " + name, function () { Gr.disconnect(G, a, b); });
      linkSel = null;
      api.say("Removed the link " + name);
      render();
    }

    function onClick(e) {
      var a = e.target.closest("[data-act]");
      if (!a || !el.contains(a)) return;
      switch (a.dataset.act) {
        case "add-node": return addNode(a);
        case "del-node": return deleteNode(a.dataset.id);
        case "unlink": return unlink(a.dataset.from, a.dataset.to);
        case "open-block": return api.select({ t: "blk", id: a.dataset.id });
      }
    }

    function onChange(e) {
      var t = e.target, f = t.dataset.f, n = t.dataset.id && Gr.node(G, t.dataset.id), v = t.value;
      if (!f || !n || f === "n-n") return; // a number is written as it is typed (onInput)
      if (f === "n-connect") { if (v) connect(n.id, v); return; }
      edit("Change the condition “" + Gr.title(ctx(), G, n) + "”", function () {
        if (f === "n-block") { n.block = v.charAt(0) === "b" ? v.slice(2) : null; n.cid = v.charAt(0) === "c" ? v.slice(2) : null; }
        else if (f === "n-is") n.is = v === "yes";
        else if (f === "n-op") {
          n.op = v;
          n.n = v === "advance" ? "" : n.n || (v === "add" ? "1" : "3");
          if (v === "advance") G.links = G.links.filter(function (l) { return l.from !== n.id; });
        } else if (f === "n-target") n.target = v;
      });
    }

    // The number of an action is written as it is typed: one step of Undo for a burst of keys.
    function onInput(e) {
      var t = e.target, n = t.dataset.f === "n-n" && Gr.node(G, t.dataset.id);
      if (n) edit("Change the number of “" + Gr.title(ctx(), G, n) + "”", function () { n.n = t.value; }, "n:" + n.id);
    }

    // --- pointer: wire a port, drag a node, pan -----------------------------------------------------

    function localPoint(e) {
      var r = inner.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }

    function onDown(e) {
      var out = e.target.closest(".rg-port-out"), hit = e.target.closest(".rg-link-hit"), node = e.target.closest(".rg-node"), id;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      if (e.target.closest("button")) return;
      if (hit) { linkSel = hit.parentNode.dataset.l; api.select(null); render(); e.preventDefault(); return; }
      if (out) {
        id = out.dataset.n;
        drag = { kind: "wire", from: id, a: dotPos(id, "out"), type: Gr.NEXT[Gr.node(G, id).type] };
        nodesBox.querySelectorAll(".rg-port-in").forEach(function (p) {
          var ok = Gr.node(G, p.dataset.n).type === drag.type;
          p.classList.toggle("is-ok", ok);
          p.classList.toggle("is-dim", !ok);
        });
        svg.querySelector(".rg-wire-temp").style.display = "";
        hint.textContent = "Drop it on the left port of a " + I.KIND[drag.type].toLowerCase() + " node.";
        hint.classList.remove("is-bad");
        e.preventDefault();
      } else if (node) {
        id = node.dataset.n;
        drag = { kind: "node", id: id, n: Gr.node(G, id), sx: e.clientX, sy: e.clientY, ox: Gr.node(G, id).x, oy: Gr.node(G, id).y, el: node, moved: false };
        e.preventDefault();
        node.focus({ preventScroll: true });
      } else if (e.target.closest(".cg-canvas")) {
        drag = { kind: "pan", sx: e.clientX, sy: e.clientY, ox: pan.x, oy: pan.y, moved: false };
        canvas.classList.add("is-panning");
      } else return;
      document.addEventListener("pointermove", onMove);
      document.addEventListener("pointerup", onUp);
      document.addEventListener("pointercancel", onUp);
    }

    function onMove(e) {
      var d = drag, dx, dy;
      if (!d) return;
      if (d.kind === "wire") { svg.querySelector(".rg-wire-temp").setAttribute("d", linkPath(d.a, localPoint(e))); return; }
      dx = e.clientX - d.sx;
      dy = e.clientY - d.sy;
      if (!d.moved && Math.hypot(dx, dy) < 3) return;
      d.moved = true;
      if (d.kind === "node") {
        d.n.x = Math.max(0, d.ox + dx);
        d.n.y = Math.max(0, d.oy + dy);
        d.el.style.left = d.n.x + "px";
        d.el.style.top = d.n.y + "px";
        drawLinks();
      } else {
        pan = { x: d.ox + dx, y: d.oy + dy };
        inner.style.transform = "translate(" + pan.x + "px," + pan.y + "px)";
      }
    }

    function onUp(e) {
      var d = drag, target, p;
      document.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerup", onUp);
      document.removeEventListener("pointercancel", onUp);
      drag = null;
      if (!d) return;
      canvas.classList.remove("is-panning");
      nodesBox.querySelectorAll(".rg-port").forEach(function (x) { x.classList.remove("is-ok", "is-dim"); });
      if (d.kind === "wire") {
        svg.querySelector(".rg-wire-temp").style.display = "none";
        target = document.elementFromPoint(e.clientX, e.clientY);
        p = target && target.closest && target.closest(".rg-port-in");
        if (p) connect(d.from, p.dataset.n);
        else { hint.textContent = "No link made. Drop it on a matching port."; hint.classList.add("is-bad"); }
      } else if (d.kind === "node") {
        if (d.moved) pos[d.id] = { x: d.n.x, y: d.n.y };
        else selectNode(d.id);
      } else if (!d.moved) clearSel();
    }

    // A focused node: arrows move it (Shift: further), Delete removes it, Enter chooses it.
    function onKey(e) {
      var node = e.target.closest && e.target.closest(".rg-node"), step = e.shiftKey ? 40 : 10, n, dx = 0, dy = 0;
      if (api.readonly()) return;
      if (node && e.target === node) {
        n = Gr.node(G, node.dataset.n);
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); return selectNode(n.id); }
        if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); return deleteNode(n.id); }
        if (e.key === "ArrowLeft") dx = -step; else if (e.key === "ArrowRight") dx = step; else if (e.key === "ArrowUp") dy = -step; else if (e.key === "ArrowDown") dy = step; else return;
        e.preventDefault();
        n.x = Math.max(0, n.x + dx);
        n.y = Math.max(0, n.y + dy);
        node.style.left = n.x + "px";
        node.style.top = n.y + "px";
        pos[n.id] = { x: n.x, y: n.y };
        drawLinks();
      } else if (linkSel && (e.key === "Delete") && !/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) {
        e.preventDefault();
        unlink(linkSel.slice(0, linkSel.indexOf(">")), linkSel.slice(linkSel.indexOf(">") + 1));
      }
    }

    var handlers = { click: onClick, change: onChange, input: onInput, keydown: onKey, pointerdown: onDown };
    Object.keys(handlers).forEach(function (t) { el.addEventListener(t, handlers[t]); });
    active = { todos: todos, reconcile: reconcile };
    render();
    return {
      render: render,
      destroy: function () {
        Object.keys(handlers).forEach(function (t) { el.removeEventListener(t, handlers[t]); });
        document.removeEventListener("pointermove", onMove);
        document.removeEventListener("pointerup", onUp);
        document.removeEventListener("pointercancel", onUp);
        el.innerHTML = "";
        active = null;
      },
    };
  }

  // The To dos of conditions that are not complete (the shell may list them with the other Checks).
  D.Conditions = {
    mount: mount,
    todos: function () { return active ? active.todos() : []; },
    reconcile: function () { if (active) active.reconcile(); },
  };
})();
