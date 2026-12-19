/* The judge screen designer, Flow tab: the flows of the screen on the rule graph editor (window.RuleGraph,
 * static/js/rule_graph_*.js, the editor of the rule sets and the scoring graphs). A sub-bar picks the flow
 * (the Run flow, then one per group); the editor's palette, toolbar and canvas draw it, wire it, move, select and
 * delete its nodes; the inspector (designer_flow_inspector.js) edits the selected node and is also the keyboard
 * way to wire ("Connect to"). The graph is a view over `doc.flows` (designer_flow_graph.js turns one into the
 * other); every change of the editor is one `api.commit` step. The server (rescue/judge/flow_graph.py) tells the
 * editor the palette, the ports, which wires are allowed and the problems of the designer's Checks that sit on a
 * node (`sel` = `node:<flow>:<node>`). RuleGraph is one editor per page: the flow on show is loaded into it
 * (`RuleGraph.load`) and the scripts load the first time the tab opens, when its canvas has a size.
 * `D.Flow` is designer_flow_model.js. Mounted by the shell: `D.FlowTab.mount(el, api)`. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var F = D.Flow, G = D.FlowGraph, U = D.BlocksUI, I = D.FlowInspector;
  var esc = U.esc;
  var HINT = "Drag from a port on the right of a node to a port on the left of the next one. Click selects, Delete removes, the wheel zooms, a drag on empty space pans. Or choose “Connect to” in the inspector.";

  // The editor's scripts, in the order the rule graph page loads them (the pop-ups are not used: the inspector is the form).
  function loadScripts(urls, done, failed) {
    var i = 0;
    (function next() {
      var s;
      if (i === urls.length) { done(); return; }
      s = document.createElement("script");
      s.src = urls[i++];
      s.onload = next;
      s.onerror = failed;
      document.head.appendChild(s);
    })();
  }

  function mount(el, api) {
    var cur = "run", loaded = null, RG = null, syncing = false, selecting = false, seen = {};
    var built = false, sub, form, palette, empty, checksBox, insp;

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

    // The editor's own page furniture (templates/rule_graph/editor.html), without the pop-up and Connect buttons.
    function build() {
      var d = api.data(), data;
      built = true;
      el.classList.add("fw");
      el.innerHTML = '<div class="fw-main"><div class="fw-sub-bar"></div>'
        + '<form id="rule-editor-form" data-rg-editor data-rg-endpoint="' + esc(d.urls.flow_graph) + '" data-rg-view-key="' + esc(location.pathname) + '#flow" novalidate>'
        + '<input type="hidden" name="csrfmiddlewaretoken" value="' + esc(d.csrf) + '"><input type="hidden" id="rg-graph" name="graph" value="">'
        + '<div class="rg-palette" id="rg-palette" data-rg-palette role="group" aria-label="Add a node"></div><p class="jd-hint fw-palnote" hidden></p>'
        + '<div class="rg-toolbar" data-rg-toolbar><div class="rg-toolbar-left">'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-duplicate title="Copy the selected nodes (Ctrl+D)" disabled>Duplicate</button>'
        + '<span class="d-inline-flex gap-1" role="group" aria-label="View">'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-zoom-out aria-label="Zoom out" title="Zoom out (-)">&minus;</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary rg-zoom-pct" data-rg-zoom-pct title="Reset to 100% (0)">100%</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-zoom-in aria-label="Zoom in" title="Zoom in (+)">+</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-zoom-fit title="Show the whole flow">Fit</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-tidy title="Put the nodes in columns, left to right">Tidy up</button></span>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-size-reset>Default size</button></div>'
        + '<div class="rg-toolbar-right"><span class="muted small" id="rg-problem-count" aria-live="polite"></span></div></div>'
        + '<div id="rg-canvas" class="rg-canvas fw-canvas" data-rg-canvas data-rg-host-undo tabindex="0" aria-label="Flow graph"><div class="fw-empty" hidden>No flow yet. Add nodes from the palette, then connect them: source → logic → action.</div></div>'
        + '</form>'
        + '<div class="panel"><div class="panel-head"><div class="panel-title">Checks for this flow</div></div><div class="panel-body fw-checks"></div></div></div>'
        + '<aside class="fw-insp panel" aria-label="Flow inspector"><div class="panel-body"></div></aside>';
      sub = el.querySelector(".fw-sub-bar");
      form = el.querySelector("form");
      palette = el.querySelector("#rg-palette");
      empty = el.querySelector(".fw-empty");
      checksBox = el.querySelector(".fw-checks");
      insp = el.querySelector(".fw-insp .panel-body");
      form.addEventListener("submit", function (e) { e.preventDefault(); });
      data = document.createElement("script");
      data.type = "application/json";
      data.id = "rg-data";
      data.textContent = JSON.stringify({ palette: d.flow_palette, hint: HINT, problems: [], ports: {}, rowNodes: [], summaries: {}, typeLines: {} });
      form.appendChild(data);
      loadScripts(JSON.parse(el.dataset.scripts), started, function () { empty.textContent = "The graph editor did not load. Reload the page."; empty.hidden = false; });
    }

    // RuleGraph is there: the ways the page sets it up (ids, extra values for the server, removal) and what it tells back.
    function started() {
      RG = window.RuleGraph;
      RG.makeId = function (prefix) { return prefix === "l" ? null : F.newNodeId(api.doc(), /^act_(set|add|raise)$/.test(prefix)); };
      RG.extra = function () { return { payload: Object.assign(D.Model.payload(), api.map() ? { map: api.map() } : {}), flow: cur }; };
      RG.confirmRemove = confirmRemove;
      RG.on("change", onGraph);
      RG.on("select", onSelect);
      RG.on("open", function (t) { var f = t.kind === "node" && insp.querySelector("select, input"); if (f) f.focus(); });
      render();
    }

    function sheet() {
      var off = api.readonly();
      Array.prototype.forEach.call(palette.querySelectorAll(".rg-pgroup"), function (g) {
        var t = g.querySelector(".rg-palette-title"), name = t && t.textContent, run = name === "Loop", score = name === "Score action";
        if (run) g.hidden = cur !== "run";
        Array.prototype.forEach.call(g.querySelectorAll(".rg-chip"), function (b) {
          b.disabled = off || (score && lib());
          b.draggable = !b.disabled;
        });
      });
      el.querySelector(".fw-palnote").hidden = !lib();
      el.querySelector(".fw-palnote").textContent = lib() ? "Score actions belong to the rule set: add them on a stage." : "";
    }

    function render() {
      var c, graph;
      follow();
      if (!built) build();
      c = ctx();
      U.paint(sub, subBar());
      U.paint(checksBox, I.checkRows(I.flowChecks(c, cur), "No problems found."));
      U.paint(insp, '<fieldset class="jd-fields"' + (api.readonly() ? " disabled" : "") + ">" + I.html(c, cur, selNode()) + "</fieldset>");
      if (!RG) return;
      sheet();
      syncing = true;
      if (loaded !== cur) {
        loaded = cur;
        seen = {};
        RG.load(G.toGraph(c, cur, null, seen));
      } else {
        graph = G.toGraph(c, cur, RG.state.graph, seen);
        if (G.sig(graph) !== G.sig(RG.state.graph)) RG.update(function () { return graph; });
      }
      syncing = false;
      empty.hidden = flow().nodes.length > 0;
      showSelection();
    }

    // The node the inspector shows is the selected one on the canvas.
    function showSelection() {
      var want = selNode(), have = RG.state.selection.kind === "node" ? RG.state.selection.id : null, node;
      if (want === have) return;
      selecting = true;
      RG.setSelection(want ? [{ kind: "node", id: want }] : [], "nofocus");
      selecting = false;
      node = want && document.getElementById("rg-node-" + want);
      if (node) RG.view.reveal(node);
    }

    function onSelect(s) {
      if (syncing || selecting) return;
      if (s.kind === "node") { if (selNode() !== s.id) api.select(nodeSel(s.id)); }
      else if (api.sel() && api.sel().t === "node") api.select(null);
    }

    // --- what the editor changed, as steps of Undo --------------------------------------------------

    function title(id) { var n = nodeIn(id); return n ? F.nodeTitle(ctx(), flow(), n, cur) : "a node"; }
    function say(text) { api.say(text); }

    function onGraph(graph) {
      var c, d, label, key = null, drawn = {};
      if (syncing) return;
      c = ctx();
      d = G.diff(c, cur, graph, lib());
      graph.nodes.forEach(function (n) { drawn[n.id] = n.label; });
      if (d.added.length) label = "Add node “" + drawn[d.added[0].id] + "”";
      else if (d.removed.length) label = "Delete node “" + title(d.removed[0]) + "”";
      else if (d.linksAdded.length) label = "Connect “" + title(d.linksAdded[0][0]) + "” to “" + title(d.linksAdded[0][1]) + "”";
      else if (d.linksRemoved.length) label = "Delete link " + title(d.linksRemoved[0][0]) + " to " + title(d.linksRemoved[0][1]);
      else if (d.moved.length) { label = "Move node “" + drawn[d.moved[0].id] + "”"; key = "mv:" + d.moved.map(function (n) { return n.id; }).join(","); }
      else { render(); return; } // nothing the flow takes (a locked link deleted): drawn back
      // A change the draft cannot take (read only, a locked node) is drawn back from the flow.
      if (!commit(label, function () { G.apply(ctx(), cur, d); }, key)) render();
      else if (d.added.length) say("Added " + drawn[d.added[0].id] + ".");
    }

    // A score action other stages share goes only after the organizer says so; a node a template's rule set owns stays.
    function confirmRemove(ids, go) {
      var f = flow(), others = F.sharedWith(api.data()), shared = ids.some(function (id) { var n = F.node(f, id); return n && n.type === "act" && F.isScore(n.do); });
      if (ids.some(function (id) { return locked(nodeIn(id)); })) { RG.say("Score actions belong to the rule set: edit them on a stage.", true); return; }
      if (shared && others.length) window.rcjConfirm("Removes this score action from " + others.join(", ") + " too.", go, "Delete the score action", { danger: true });
      else go();
    }

    // --- changes from the inspector ----------------------------------------------------------------

    function connect(a, b) {
      var c = ctx(), f = flow(), from = F.node(f, a), to = F.node(f, b), done = false;
      if (!from || !to) return;
      if (!F.canLink(c, from, to) || locked(to)) { say(locked(to) ? "Score actions belong to the rule set: edit them on a stage." : F.whyNot(from)); return; }
      commit("Connect “" + title(a) + "” to “" + title(b) + "”", function () { done = F.connect(ctx(), cur, a, b); });
      if (done) say("Connected " + title(a) + " to " + title(b) + ".");
    }

    function deleteNode(id) {
      var name = title(id), n = nodeIn(id);
      if (!n || locked(n)) return;
      confirmRemove([id], function () {
        commit("Delete node “" + name + "”", function () { F.removeNode(F.ensureFlow(api.doc(), cur), id); });
        if (selNode() === id) api.select(null);
        say("Deleted " + name + ".");
      });
    }

    function unlink(from, to) {
      if (locked(nodeIn(to))) return;
      var name = title(from) + " to " + title(to);
      commit("Delete link " + name, function () { F.disconnect(F.ensureFlow(api.doc(), cur), from, to); });
      say("Removed the link " + name + ".");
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
        case "flow": cur = a.dataset.key; api.select({ t: "flow", id: cur }); return;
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

    el.addEventListener("click", onClick);
    el.addEventListener("change", onChange);
    el.addEventListener("input", onInput);
    render();
    return {
      render: render,
      destroy: function () {
        el.removeEventListener("click", onClick);
        el.removeEventListener("change", onChange);
        el.removeEventListener("input", onInput);
      },
    };
  }

  D.FlowTab = { mount: mount };
})();
