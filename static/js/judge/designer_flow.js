/* The judge screen designer, Flow tab: the flows of the screen drawn as graphs with the look of the
 * rule graph editor (rule_graph.css: rg-node, rg-port, rg-link). A sub-bar picks the flow (the Run
 * flow, then one per group), a palette adds nodes, a drag from an output dot to an input dot wires
 * them, a ✕ at the middle of every link deletes it, and the inspector (designer_flow_inspector.js)
 * edits the selected node: it is also the keyboard way to wire ("Connect to"). The graph is a view
 * over `doc.flows`; every edit is one `api.commit` step. The problems come from the server
 * (`api.data().checks`, `sel` = `node:<flow>:<node>`) and are drawn on the node.
 * `D.Flow` is designer_flow_model.js. Mounted by the shell: `D.FlowTab.mount(el, api)`. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var F = D.Flow, U = D.BlocksUI, I = D.FlowInspector;
  var esc = U.esc;
  var HINT = "Drag from a round port on the right of a node to a port on the left of the next one. A ✕ on a link deletes it. Or choose “Connect to” in the inspector.";

  function mount(el, api) {
    var cur = "run", linkSel = null, pan = { x: 10, y: 10 }, drag = null, built = false;
    var sub, pal, canvas, inner, svg, nodesBox, lxBox, hint, checksBox, insp;

    function ctx() { return { api: api, doc: api.doc(), data: api.data(), controls: api.controls() }; }
    function lib() { return api.library(); }

    // "run:n3" -> {key: "run", id: "n3"}
    function splitSel(id) { var i = id.indexOf(":"); return { key: id.slice(0, i), id: id.slice(i + 1) }; }
    function selNode() {
      var s = api.sel(), p;
      if (!s || s.t !== "node") return null;
      p = splitSel(s.id);
      return p.key === cur ? p.id : null;
    }
    function nodeSel(id) { return { t: "node", id: cur + ":" + id }; }

    // The flow the selection names comes on show; one that no longer exists falls back to the Run flow.
    function follow() {
      var s = api.sel(), p, keys = F.flowKeys(api.doc());
      if (s && s.t === "node") { p = splitSel(s.id); if (keys.indexOf(p.key) >= 0) cur = p.key; }
      else if (s && s.t === "flow" && keys.indexOf(s.id) >= 0) cur = s.id;
      if (keys.indexOf(cur) < 0) cur = "run";
    }

    function flow() { return F.flowOf(api.doc(), cur); }
    function nodeIn(id) { return F.node(flow(), id); }
    // In a template the rule set owns the score actions and what feeds them: they only show.
    function locked(n) { return !!n && lib() && !!F.lockedSet(flow())[n.id]; }

    // One step of Undo; a change of the Run flow may grow a group's tile, so every group is refitted
    // in the same step (the server refuses a tile under its group's minimum).
    function commit(label, fn, key) {
      return api.commit(label, function () { fn(); D.Layouts.refitGroups(api.doc(), api.data().bundle.tiles); }, key);
    }

    // --- the checks of the server, by node ----------------------------------------------------------

    function problems() {
      var out = {};
      (api.data().checks || []).forEach(function (k) {
        var p = (k.sel || "").split(":");
        if (p[0] !== "node" || p[1] !== cur) return;
        var id = p.slice(2).join(":");
        if (!out[id] || (k.level === "must" && out[id].level !== "must")) out[id] = k;
      });
      return out;
    }

    function mustIn(key) {
      return (api.data().checks || []).filter(function (k) { return k.level === "must" && (k.sel || "").indexOf("node:" + key + ":") === 0; }).length;
    }

    // --- drawing -----------------------------------------------------------------------------------

    function subBar() {
      var doc = api.doc(), keys = F.flowKeys(doc);
      return '<span class="form-label m-0">Flow of</span><div class="btn-group" role="group" aria-label="Flow">' + keys.map(function (k) {
        var must = mustIn(k), on = k === cur;
        return '<button type="button" class="btn btn-sm ' + (on ? "btn-primary" : "btn-outline-secondary") + '" aria-pressed="' + on + '" data-act="flow" data-key="' + esc(k) + '">'
          + (k === "run" ? "Run flow" : "Group · " + esc((F.group(doc, k) || {}).label || k)) + (must ? ' <span class="pill danger">' + must + "</span>" : "") + "</button>";
      }).join("") + '</div><span class="jd-hint">' + (cur === "run" ? "Which groups the judge sees, driven by the map." : "What happens inside this group: conditions on its blocks, the map and the run.") + "</span>";
    }

    // "Add node": one menu per kind of node (app dropdown), so the canvas keeps the room.
    var MENU = ["Loop", "Source", "Logic", "Screen action", "Score action"];
    function paletteHtml() {
      var off = api.readonly(), all = F.palette();
      return '<span class="form-label m-0">Add node</span>' + all.map(function (g, gi) {
        var score = g[2] === "score", dis = off || (score && lib()), name = MENU[gi];
        if (g[2] === "run" && cur !== "run") return "";
        if (dis) return '<button type="button" class="btn btn-sm rg-chip" style="--c:' + g[1] + '" disabled>' + name + " ▾</button>";
        return '<details class="jd-menu fw-add"><summary class="btn btn-sm rg-chip" style="--c:' + g[1] + '">' + name + ' ▾</summary><div class="jd-menu-body fw-menu" role="group" aria-label="' + esc(g[0]) + '">'
          + g[3].map(function (it, i) { return '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="add-node" data-p="' + gi + '" data-i="' + i + '">' + esc(it[0]) + "</button>"; }).join("") + "</div></details>";
      }).join("") + (lib() ? '<span class="jd-hint">Score actions belong to the rule set: add them on a stage.</span>' : "");
    }

    function port(dir, label, id) {
      return '<span class="rg-port rg-port-' + dir + '" data-port="' + dir + '" data-n="' + esc(id) + '"><i class="rg-dot"></i><span class="rg-port-label">' + esc(label) + "</span></span>";
    }

    function nodeHtml(c, f, n, probs) {
      var score = n.type === "act" && F.isScore(n.do), p = probs[n.id], sel = selNode() === n.id, sub = "";
      var title = F.nodeTitle(c, f, n, cur);
      if (n.type === "act") sub = score ? '<span class="pill warn">Changes scores</span>' : '<span class="jd-hint">Screen only · no score effect</span>';
      if (p) sub += '<div class="fw-prob ' + (p.level === "must" ? "is-must" : "") + '">' + (p.level === "must" ? "✕ " : "") + esc(p.text) + "</div>";
      return '<div class="rg-node fw-' + esc(n.type) + (sel ? " is-selected" : "") + (p ? (p.level === "must" ? " rg-invalid" : " rg-note") : "") + '" data-n="' + esc(n.id) + '" tabindex="0" role="group" aria-label="' + esc(F.kindText(n) + ": " + title) + '" style="--c:' + F.colorOf(n) + ";left:" + (Math.round(Number(n.x)) || 0) + "px;top:" + (Math.round(Number(n.y)) || 0) + 'px">'
        + '<div class="rg-node-head" data-nh title="' + esc(title) + '"><div class="rg-node-title">' + esc(title) + '</div><div class="rg-node-type"><span class="rg-node-kind">' + esc(F.kindText(n)) + "</span></div></div>"
        + '<div class="rg-port-row">' + (F.IN[n.type].length ? port("in", F.PORT_LABEL[n.type], n.id) : '<span class="rg-port-gap"></span>') + '<span class="rg-port-gap"></span>'
        + (n.type !== "act" ? port("out", F.OUT_LABEL[n.type] || "then", n.id) : "") + "</div>" + (sub ? '<div class="fw-sub">' + sub + "</div>" : "") + "</div>";
    }

    function nodeEl(id) {
      return Array.prototype.filter.call(nodesBox.children, function (n) { return n.dataset.n === id; })[0] || null;
    }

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

    // The links; each has a ✕ at its middle (a 44 px target) so a touch screen can delete it.
    function drawLinks() {
      var f = flow(), h = "", x = "", c = ctx();
      f.links.forEach(function (l) {
        var a = dotPos(l.from, "out"), b = dotPos(l.to, "in"), key = l.from + ">" + l.to, from = F.node(f, l.from), to = F.node(f, l.to), d;
        if (!a || !b || !from) return;
        d = linkPath(a, b);
        h += '<g class="rg-link' + (linkSel === key ? " is-selected" : "") + '" data-l="' + esc(key) + '"><path class="rg-link-line" d="' + d + '" stroke="' + F.colorOf(from) + '"/><path class="rg-link-hit" d="' + d + '"/></g>';
        if (!locked(to)) x += '<button type="button" class="rg-link-x fw-x' + (linkSel === key ? " is-selected" : "") + '" style="left:' + (a.x + b.x) / 2 + "px;top:" + (a.y + b.y) / 2 + 'px" data-act="unlink" data-from="' + esc(l.from) + '" data-to="' + esc(l.to)
          + '" aria-label="Delete the link ' + esc(F.nodeTitle(c, f, from, cur)) + " to " + esc(F.nodeTitle(c, f, to, cur)) + '">✕</button>';
      });
      svg.innerHTML = h + '<path class="rg-wire-temp" d="" stroke="#8b8280" style="display:none"/>';
      lxBox.innerHTML = x;
    }

    function render() {
      var c, f, probs;
      follow();
      c = ctx();
      f = flow();
      if (!built) {
        built = true;
        el.classList.add("fw");
        el.innerHTML = '<div class="fw-main"><div class="fw-sub-bar"></div><div class="fw-pal fw-addbar"></div>'
          + '<div class="rg-canvas fw-canvas" tabindex="0" aria-label="Flow graph"><div class="rg-view"><div class="rg-inner"><svg class="rg-links" width="1" height="1"></svg><div class="fw-nodes"></div><div class="fw-lx"></div></div></div></div>'
          + '<p class="rg-hint" role="status"></p><div class="panel"><div class="panel-head"><div class="panel-title">Checks for this flow</div></div><div class="panel-body fw-checks"></div></div></div>'
          + '<aside class="fw-insp panel" aria-label="Flow inspector"><div class="panel-body"></div></aside>';
        sub = el.querySelector(".fw-sub-bar");
        pal = el.querySelector(".fw-pal");
        canvas = el.querySelector(".fw-canvas");
        inner = el.querySelector(".rg-inner");
        svg = el.querySelector(".rg-links");
        nodesBox = el.querySelector(".fw-nodes");
        lxBox = el.querySelector(".fw-lx");
        hint = el.querySelector(".rg-hint");
        checksBox = el.querySelector(".fw-checks");
        insp = el.querySelector(".fw-insp .panel-body");
        hint.textContent = HINT;
      }
      probs = problems();
      U.paint(sub, subBar());
      U.paint(pal, paletteHtml());
      inner.style.transform = "translate(" + pan.x + "px," + pan.y + "px)";
      U.paint(nodesBox, f.nodes.map(function (n) { return nodeHtml(c, f, n, probs); }).join("") + (f.nodes.length ? "" : '<div class="fw-empty">No flow yet. Add nodes from the palette, then connect them: source → logic → action.</div>'));
      drawLinks();
      U.paint(checksBox, I.checkRows(I.flowChecks(c, cur), "No problems found."));
      U.paint(insp, '<fieldset class="jd-fields"' + (api.readonly() ? " disabled" : "") + ">" + I.html(c, cur, selNode()) + "</fieldset>");
    }

    // --- changes -----------------------------------------------------------------------------------

    function title(id) { var n = nodeIn(id); return n ? F.nodeTitle(ctx(), flow(), n, cur) : "a node"; }

    function say(text) { api.say(text); }

    function connect(a, b) {
      var c = ctx(), f = flow(), from = F.node(f, a), to = F.node(f, b), done = false, label;
      if (!from || !to) return;
      if (!F.canLink(c, from, to) || locked(to)) { hint.textContent = locked(to) ? "Score actions belong to the rule set: edit them on a stage." : F.whyNot(from); hint.classList.add("is-bad"); return; }
      hint.textContent = HINT;
      hint.classList.remove("is-bad");
      label = "Connect “" + title(a) + "” to “" + title(b) + "”";
      commit(label, function () { done = F.connect(ctx(), cur, a, b); });
      if (done) say("Connected " + title(a) + " to " + title(b) + ".");
    }

    function addNode(a) {
      var spec = Object.assign({}, F.palette()[Number(a.dataset.p)][3][Number(a.dataset.i)][1]), made = null;
      commit("Add node “" + spec.type + "”", function () { made = F.addNode(ctx(), cur, spec, Math.round(-pan.y)); });
      if (!made) return;
      linkSel = null;
      api.select(nodeSel(made.id));
      reveal(made.id);
      say("Added " + F.kindText(made).toLowerCase() + " " + title(made.id) + ".");
    }

    // Pan the canvas so a node is inside it (a new node may land below what is on show).
    function reveal(id) {
      var n = nodeEl(id), r, c;
      if (!n) return;
      r = n.getBoundingClientRect();
      c = canvas.getBoundingClientRect();
      if (r.bottom > c.bottom - 8) pan.y -= r.bottom - c.bottom + 16;
      if (r.top < c.top + 8) pan.y += c.top - r.top + 16;
      if (r.right > c.right - 8) pan.x -= r.right - c.right + 16;
      if (r.left < c.left + 8) pan.x += c.left - r.left + 16;
      inner.style.transform = "translate(" + pan.x + "px," + pan.y + "px)";
      drawLinks();
    }

    function deleteNode(id) {
      var name = title(id), n = nodeIn(id), others = F.sharedWith(api.data());
      if (!n || locked(n)) return;
      function go() {
        commit("Delete node “" + name + "”", function () { F.removeNode(F.ensureFlow(api.doc(), cur), id); });
        if (selNode() === id) api.select(null);
        say("Deleted " + name + ".");
      }
      if (n.type === "act" && F.isScore(n.do) && others.length) window.rcjConfirm("Removes this score action from " + others.join(", ") + " too.", go, "Delete the score action", { danger: true });
      else go();
    }

    function unlink(from, to) {
      if (locked(nodeIn(to))) return;
      var name = title(from) + " to " + title(to);
      commit("Delete link " + name, function () { F.disconnect(F.ensureFlow(api.doc(), cur), from, to); });
      linkSel = null;
      say("Removed the link " + name + ".");
      render();
    }

    // The server only takes whole numbers: 2.5 becomes 2; empty or not a number leaves the node incomplete.
    function wholeNumber(v) {
      var x = v === "" ? NaN : Number(v);
      return isFinite(x) ? Math.trunc(x) : "";
    }

    function setField(id, k, v) {
      var n = nodeIn(id), before = n && title(id);
      if (!n || locked(n)) return;
      commit("Change “" + before + "”", function () {
        var c = ctx(), x = F.node(F.ensureFlow(c.doc, cur), id);
        if (k === "n") x.n = wholeNumber(v);
        else x[k] = v;
        if (k === "do" || k === "key" || k === "block" || k === "tgt") F.fixNode(c.doc, x, c.data);
        if (k === "key" || k === "block") F.fixConds(c, F.flowOf(c.doc, cur));
      }, k === "n" ? "nn:" + id : null);
    }

    // --- events ------------------------------------------------------------------------------------

    function onClick(e) {
      var a = e.target.closest("[data-act]"), chk = e.target.closest("[data-chk]");
      if (chk && el.contains(chk)) { api.select(U.selOf(chk.dataset.chk)); return; }
      if (!a || !el.contains(a)) return;
      switch (a.dataset.act) {
        case "flow": linkSel = null; cur = a.dataset.key; api.select({ t: "flow", id: cur }); return;
        case "add-node": closeMenus(null); return addNode(a);
        case "del-node": return deleteNode(a.dataset.id);
        case "unlink": return unlink(a.dataset.from, a.dataset.to);
        case "open-block": return api.select({ t: "blk", id: a.dataset.id });
        case "goto-node": cur = a.dataset.key; return api.select({ t: "node", id: a.dataset.key + ":" + a.dataset.id });
      }
    }

    function onChange(e) {
      var t = e.target, f = t.dataset.f, id = t.dataset.id;
      if (!f) return;
      if (f === "connect") { if (t.value) connect(id, t.value); return; }
      if (f.indexOf("nf-") === 0 && f !== "nf-n") setField(id, f.slice(3), t.value);
    }

    // A number is written as it is typed: one step of Undo for a burst of keys.
    function onInput(e) {
      var t = e.target;
      if (t.dataset.f === "nf-n") setField(t.dataset.id, "n", t.value);
    }

    function onKey(e) {
      var typing = /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName), node = e.target.closest && e.target.closest(".rg-node"), n, step;
      if (typing || e.target.closest("button")) return;
      if (e.key === "Delete" || e.key === "Backspace") {
        if (linkSel) { e.preventDefault(); unlink(linkSel.slice(0, linkSel.indexOf(">")), linkSel.slice(linkSel.indexOf(">") + 1)); }
        else if (node) { e.preventDefault(); deleteNode(node.dataset.n); }
      } else if (node && /^Arrow/.test(e.key) && !api.readonly()) {
        n = nodeIn(node.dataset.n);
        step = e.shiftKey ? 40 : 10;
        e.preventDefault();
        commit("Move node “" + title(n.id) + "”", function () {
          var x = F.node(F.ensureFlow(api.doc(), cur), n.id);
          if (e.key === "ArrowLeft") x.x = Math.max(0, x.x - step);
          if (e.key === "ArrowRight") x.x += step;
          if (e.key === "ArrowUp") x.y = Math.max(0, x.y - step);
          if (e.key === "ArrowDown") x.y += step;
        }, "mv:" + n.id);
        var again = nodeEl(n.id);
        if (again) again.focus({ preventScroll: true });
      } else if (node && e.key === "Enter") api.select(nodeSel(node.dataset.n));
    }

    // --- pointer: wire a port, drag a node, pan -----------------------------------------------------

    function localPoint(e) { var r = inner.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }

    function onDown(e) {
      var out = e.target.closest(".rg-port-out"), hit = e.target.closest(".rg-link-hit"), node = e.target.closest(".rg-node"), id, c, f, from;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      if (e.target.closest("button, select, input")) return;
      if (hit) { linkSel = hit.parentNode.dataset.l; api.select(null); render(); e.preventDefault(); return; }
      if (out && !api.readonly()) {
        id = out.dataset.n;
        c = ctx();
        f = flow();
        from = F.node(f, id);
        drag = { kind: "wire", from: id, a: dotPos(id, "out") };
        nodesBox.querySelectorAll(".rg-port-in").forEach(function (p) {
          var ok = F.canLink(c, from, F.node(f, p.dataset.n)) && !locked(F.node(f, p.dataset.n));
          p.classList.toggle("is-ok", ok);
          p.classList.toggle("is-dim", !ok);
        });
        svg.querySelector(".rg-wire-temp").style.display = "";
        hint.textContent = "Drop it on a highlighted port.";
        hint.classList.remove("is-bad");
        e.preventDefault();
      } else if (node) {
        id = node.dataset.n;
        drag = { kind: "node", id: id, n: nodeIn(id), sx: e.clientX, sy: e.clientY, ox: nodeIn(id).x, oy: nodeIn(id).y, el: node, moved: false };
        node.focus({ preventScroll: true });
        e.preventDefault();
      } else if (e.target.closest(".fw-canvas")) {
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
        d.nx = Math.max(0, Math.round(d.ox + dx));
        d.ny = Math.max(0, Math.round(d.oy + dy));
        d.el.style.left = d.nx + "px";
        d.el.style.top = d.ny + "px";
        d.n.x = d.nx;
        d.n.y = d.ny;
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
        else { hint.textContent = "No link made. Drop it on a highlighted port."; hint.classList.add("is-bad"); }
      } else if (d.kind === "node") {
        if (d.moved) {
          d.n.x = d.ox;
          d.n.y = d.oy; // the step of Undo starts from where the node was
          commit("Move node “" + F.nodeTitle(ctx(), flow(), d.n, cur) + "”", function () { var x = F.node(F.ensureFlow(api.doc(), cur), d.id); x.x = d.nx; x.y = d.ny; });
        } else { linkSel = null; api.select(nodeSel(d.id)); }
      } else if (!d.moved && (linkSel || selNode())) { linkSel = null; api.select(null); }
    }

    function closeMenus(except) {
      el.querySelectorAll("details.fw-add[open]").forEach(function (d) { if (d !== except) d.open = false; });
    }
    function onOutside(e) { if (!e.target.closest || !e.target.closest("details.fw-add")) closeMenus(null); }
    el.addEventListener("toggle", function (e) { if (e.target.open) closeMenus(e.target); }, true);
    document.addEventListener("click", onOutside);
    el.addEventListener("click", onClick);
    el.addEventListener("change", onChange);
    el.addEventListener("input", onInput);
    el.addEventListener("keydown", onKey);
    el.addEventListener("pointerdown", onDown);
    render();
    return {
      render: render,
      destroy: function () {
        ["click", "change", "input", "keydown", "pointerdown"].forEach(function (t) { el.removeEventListener(t, { click: onClick, change: onChange, input: onInput, keydown: onKey, pointerdown: onDown }[t]); });
        document.removeEventListener("click", onOutside);
        document.removeEventListener("pointermove", onMove);
        document.removeEventListener("pointerup", onUp);
        document.removeEventListener("pointercancel", onUp);
        el.innerHTML = "";
      },
    };
  }

  D.FlowTab = { mount: mount };
})();
