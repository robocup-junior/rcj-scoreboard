/* The judge screen designer, Flow tab: the flows of the screen on the rule graph editor (window.RuleGraph,
 * static/js/rule_graph_*.js, the editor of the rule sets and the scoring graphs), page furniture and pop-ups
 * included. The 'Flow of' bar picks the flow (the Run flow, then one per group); the editor's palette, toolbar and
 * canvas, in one card, draw it, wire it, move, select and delete its nodes; double-click (or Enter) on a node opens its
 * settings in the editor's pop-up (rule_graph_dialogs.js, the server's form: rescue/judge/flow_editor.py), and so does
 * the Connect pop-up. The graph is a view over `doc.flows` (designer_flow_graph.js turns one into the other); every
 * change of the editor, a pop-up's Apply too, is one `api.commit` step. The server tells the editor the palette, the
 * ports, which wires are allowed and the problems of the designer's Checks that sit on a node (`sel` =
 * `node:<flow>:<node>`). RuleGraph is one editor per page: the flow on show is loaded into it (`RuleGraph.load`) and
 * the scripts load the first time the tab opens, when its canvas has a size.
 * `D.Flow` is designer_flow_model.js. Mounted by the shell: `D.FlowTab.mount(el, api)`. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var F = D.Flow, G = D.FlowGraph, U = D.BlocksUI;
  var esc = U.esc;
  var INFO = "Click a node or a link to select it, double-click (or press Enter) to change it, and Delete removes the selection. The wheel zooms and a drag on empty space moves the view; Shift-drag selects several nodes and Ctrl+D duplicates them. Add a node from the buttons above (click it, or drag it onto the canvas), then wire it to the others: drag from a port, or press C on a node (or the Connect button) to pick what to wire it to. Undo and Redo are the page's, at the top.";

  // The editor's scripts, in the order the rule graph page loads them.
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
    var built = false, sub, form, palette, empty, checksBox, rulesBox;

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

    // The server checks whose `sel` names a node of this flow, or the flow itself.
    function flowChecks(key) {
      return (api.data().checks || []).filter(function (k) { return (k.sel || "").indexOf("node:" + key + ":") === 0 || k.sel === "flow:" + key; });
    }

    function mustIn(key) { return flowChecks(key).filter(function (k) { return k.level === "must"; }).length; }

    // --- drawing -----------------------------------------------------------------------------------

    function subBar() {
      var doc = api.doc(), keys = F.flowKeys(doc);
      return '<span class="form-label m-0">Flow of</span><div class="btn-group" role="group" aria-label="Flow">' + keys.map(function (k) {
        var must = mustIn(k), on = k === cur;
        return '<button type="button" class="btn btn-sm ' + (on ? "btn-primary" : "btn-outline-secondary") + '" aria-pressed="' + on + '" data-act="flow" data-key="' + esc(k) + '">'
          + (k === "run" ? "Run flow" : "Group · " + esc((F.group(doc, k) || {}).label || k)) + (must ? ' <span class="pill danger">' + must + "</span>" : "") + "</button>";
      }).join("") + '</div><span class="jd-hint">' + (cur === "run" ? "Which groups the judge sees, driven by the map." : "What happens inside this group: conditions on its blocks, the map and the run.") + "</span>";
    }

    // What the flow says in words: for a group, how it is shown and a sentence per action; for the Run flow, the map.
    function rulesHtml(c) {
      var run = cur === "run", g = !run && F.group(c.doc, cur), when = g && F.whenInfo(c, cur), rules = g ? F.ruleSentences(c, cur) : [], i = c.data.facts_info, out = "";
      if (run) {
        if (lib()) return '<p class="jd-hint">A template has no map: the flow reads the map of the stage that copies it.</p>';
        out = i ? (i.stretches ? "The stage's map has " + i.stretches + " stretch" + (i.stretches === 1 ? "" : "es") + "." : i.tiles ? "The stage's map has tiles the judge picks." : i.kind ? "The stage's map has no stretches or picked tiles to loop over." : "The stage has no map yet.") : "";
        return '<p class="jd-hint">The Run flow decides which groups the judge sees: a loop goes through what the map knows (stretches, tiles); a step shows a group, and a branch can show another group when a map fact holds. ' + esc(out) + "</p>";
      }
      out = '<p><b>How it is shown:</b> ' + esc(F.REPEAT_WORDS[F.repeatOf(c.doc, cur)]) + (when.cond ? " · when " + esc(when.text) : "") + "</p>"
        + (when.node ? '<p><button type="button" class="btn btn-sm btn-outline-secondary" data-act="goto-node" data-key="run" data-id="' + esc(when.node) + '">Select it in the Run flow</button></p>' : "");
      return out + (rules.map(function (r) {
        return '<button type="button" class="jd-check" data-act="goto-node" data-key="' + esc(cur) + '" data-id="' + esc(r.id) + '"><span>' + esc(r.text) + (r.score ? " " + U.pill("Changes scores", "warn") : "") + "</span></button>";
      }).join("") || '<p class="jd-hint">No rules yet. Add nodes from the palette.</p>');
    }

    // The editor's own page furniture (templates/rule_graph/editor.html) in one card, then the designer's own cards.
    function build() {
      var d = api.data(), data;
      built = true;
      el.classList.add("fw");
      el.innerHTML = '<div class="fw-sub-bar"></div>'
        + '<div class="panel fw-card"><div class="panel-head"><div class="panel-title">Flow</div></div><div class="panel-body">'
        + '<form id="rule-editor-form" data-rg-editor data-rg-endpoint="' + esc(d.urls.flow_graph) + '" data-rg-view-key="' + esc(location.pathname) + '#flow" novalidate>'
        + '<input type="hidden" name="csrfmiddlewaretoken" value="' + esc(d.csrf) + '"><input type="hidden" id="rg-graph" name="graph" value="">'
        + '<div class="rg-palette" id="rg-palette" data-rg-palette role="group" aria-label="Add a node"></div><p class="jd-hint fw-palnote" hidden></p>'
        + '<div class="rg-toolbar" data-rg-toolbar><div class="rg-toolbar-left">'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-duplicate title="Copy the selected nodes (Ctrl+D)" disabled>Duplicate</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-connect-selected title="Wire the selected node to others without a mouse" disabled>Connect</button>'
        + '<span class="d-inline-flex gap-1" role="group" aria-label="View">'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-zoom-out aria-label="Zoom out" title="Zoom out (-)">&minus;</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary rg-zoom-pct" data-rg-zoom-pct title="Reset to 100% (0)">100%</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-zoom-in aria-label="Zoom in" title="Zoom in (+)">+</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-zoom-fit title="Show the whole flow">Fit</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-tidy title="Put the nodes in columns, left to right">Tidy up</button></span>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-rg-size-reset>Default size</button></div>'
        + '<div class="rg-toolbar-right"><details class="info-tip"><summary aria-label="About the editor" title="About the editor">i</summary><div class="info-tip-body rg-info"><strong>Mouse and keyboard</strong><p class="mb-2">' + esc(INFO) + "</p></div></details>"
        + '<span class="muted small" id="rg-problem-count" aria-live="polite"></span></div></div>'
        + '<div id="rg-canvas" class="rg-canvas fw-canvas" data-rg-canvas data-rg-host-undo' + (api.readonly() ? " data-rg-readonly" : "") + ' tabindex="0" aria-label="Flow graph"><div class="fw-empty" hidden>No flow yet. Add nodes from the palette, then connect them: source → logic → action.</div></div>'
        + '</form></div></div>'
        + '<details class="panel fw-rules"><summary>What this flow says</summary><div class="panel-body fw-say"></div></details>'
        + '<div class="panel"><div class="panel-head"><div class="panel-title">Checks for this flow</div></div><div class="panel-body fw-checks"></div></div>'
        + '<dialog id="rg-dialog" class="rg-dialog" data-rg-dialog aria-labelledby="rg-popup-title"></dialog>';
      sub = el.querySelector(".fw-sub-bar");
      form = el.querySelector("form");
      palette = el.querySelector("#rg-palette");
      empty = el.querySelector(".fw-empty");
      checksBox = el.querySelector(".fw-checks");
      rulesBox = el.querySelector(".fw-say");
      form.addEventListener("submit", function (e) { e.preventDefault(); });
      data = document.createElement("script");
      data.type = "application/json";
      data.id = "rg-data";
      data.textContent = JSON.stringify({ palette: d.flow_palette, problems: [], ports: {}, rowNodes: [], summaries: {}, typeLines: {} });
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
      U.paint(checksBox, U.checks(flowChecks(cur), "No problems found."));
      U.paint(rulesBox, rulesHtml(c));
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

    // The node selected elsewhere (a Check, "Select it in the Run flow") is the selected one on the canvas.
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

    function onGraph(graph) {
      var c, d, label, key = null, drawn = {};
      if (syncing) return;
      c = ctx();
      d = G.diff(c, cur, graph, lib());
      graph.nodes.forEach(function (n) { drawn[n.id] = n.label; });
      if (d.changed.length) label = "Change “" + title(d.changed[0].id) + "”";
      else if (d.added.length) label = "Add node “" + drawn[d.added[0].id] + "”";
      else if (d.removed.length) label = "Delete node “" + title(d.removed[0]) + "”";
      else if (d.linksAdded.length) label = "Connect “" + title(d.linksAdded[0][0]) + "” to “" + title(d.linksAdded[0][1]) + "”";
      else if (d.linksRemoved.length) label = "Delete link " + title(d.linksRemoved[0][0]) + " to " + title(d.linksRemoved[0][1]);
      else if (d.moved.length) { label = "Move node “" + drawn[d.moved[0].id] + "”"; key = "mv:" + d.moved.map(function (n) { return n.id; }).join(","); }
      else { render(); return; } // nothing the flow takes (a locked link deleted): drawn back
      // A change the draft cannot take (read only, a locked node) is drawn back from the flow.
      if (!commit(label, function () { G.apply(ctx(), cur, d); }, key)) render();
      else if (d.added.length) api.say("Added " + drawn[d.added[0].id] + ".");
    }

    // A score action other stages share goes only after the organizer says so; a node a template's rule set owns stays.
    function confirmRemove(ids, go) {
      var f = flow(), others = F.sharedWith(api.data()), shared = ids.some(function (id) { var n = F.node(f, id); return n && n.type === "act" && F.isScore(n.do); });
      if (ids.some(function (id) { return locked(nodeIn(id)); })) { RG.say("Score actions belong to the rule set: edit them on a stage.", true); return; }
      if (shared && others.length) window.rcjConfirm("Removes this score action from " + others.join(", ") + " too.", go, "Delete the score action", { danger: true });
      else go();
    }

    // --- events ------------------------------------------------------------------------------------

    function onClick(e) {
      var a = e.target.closest("[data-act]"), chk = e.target.closest("[data-chk]");
      if (chk && el.contains(chk)) { api.jump(chk.dataset.chk); return; }
      if (!a || !el.contains(a)) return;
      switch (a.dataset.act) {
        case "flow": cur = a.dataset.key; api.select({ t: "flow", id: cur }); return;
        case "goto-node": cur = a.dataset.key; return api.select({ t: "node", id: a.dataset.key + ":" + a.dataset.id });
      }
    }

    el.addEventListener("click", onClick);
    render();
    return {
      render: render,
      destroy: function () { el.removeEventListener("click", onClick); },
    };
  }

  D.FlowTab = { mount: mount };
})();
