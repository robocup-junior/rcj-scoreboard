/* The judge screen designer, Blocks tab: the table of blocks and of groups, the Checks about them
 * and the inspector of the selected one (designer_block_inspector.js). Mounted by the shell:
 * `D.Blocks.mount(el, api)` returns `{render(), destroy()}`. Every change goes through
 * `api.commit(label, fn)`, so it is one step of Undo; the forms for a new block or group are
 * session state until Add. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var U = D.BlocksUI, O = D.BlockOps, I = D.BlockInspector;
  var esc = U.esc;

  function mount(el, api) {
    var form = null, main, insp;

    function ctx() { return { api: api, doc: api.doc(), controls: api.controls(), data: api.data() }; }
    function isSel(t, id) { var s = api.sel(); return !!s && s.t === t && s.id === id; }

    // --- the lists ---------------------------------------------------------------------------------

    function blocksTable(c) {
      return '<div class="panel"><div class="panel-head"><div class="panel-title">Blocks <span class="muted">· ' + c.doc.blocks.length + "</span></div>"
        + '<button type="button" class="btn btn-sm btn-primary" data-act="new-block"' + (api.readonly() ? " disabled" : "") + ">+ New block</button></div>"
        + '<div class="table-wrap"><table class="table table-sm bk-table"><thead><tr><th scope="col">Block</th><th scope="col">Kind</th>' + (api.library() ? "" : '<th scope="col">Linked to</th>') + '<th scope="col">On screen</th>' + (api.library() ? "" : '<th scope="col">Source</th>') + '</tr></thead><tbody>'
        + (c.doc.blocks.map(function (b) {
          var g = O.groupOf(c.doc, b.id);
          return '<tr class="' + (isSel("blk", b.id) ? "is-selected" : "") + '" data-sel="blk:' + esc(b.id) + '"><td><button type="button" class="bk-pick" data-sel="blk:' + esc(b.id) + '"><b>' + esc(b.label || "Untitled block") + "</b></button>"
            + (g ? '<div class="jd-hint">in group ' + esc(g.label) + "</div>" : "") + "</td>"
            + "<td>" + esc(U.KIND[b.kind]) + (O.controlOf(c, b) ? " " + U.pill("Question", "accent") : "") + "</td>" + (api.library() ? "" : "<td>" + I.linkWords(c, b) + "</td>") + "<td>" + I.whereChips(O.whereRef(c.doc, b.id)) + "</td>" + (api.library() ? "" : "<td>" + I.srcTag(c, b) + "</td>") + "</tr>";
        }).join("") || '<tr><td colspan="' + (api.library() ? 3 : 5) + '" class="jd-hint">No blocks yet.</td></tr>') + "</tbody></table></div></div>";
    }

    function groupsTable(c) {
      return '<div class="panel"><div class="panel-head"><div class="panel-title">Groups <span class="muted">· ' + c.doc.groups.length + "</span></div>"
        + '<button type="button" class="btn btn-sm btn-primary" data-act="new-group"' + (api.readonly() ? " disabled" : "") + ">+ New group</button></div>"
        + '<div class="table-wrap"><table class="table table-sm bk-table"><thead><tr><th scope="col">Group</th><th scope="col">Made of</th><th scope="col">Repeats</th><th scope="col">On screen</th>' + (api.library() ? "" : '<th scope="col">Source</th>') + '</tr></thead><tbody>'
        + (c.doc.groups.map(function (g) {
          return '<tr class="' + (isSel("grp", g.id) ? "is-selected" : "") + '" data-sel="grp:' + esc(g.id) + '"><td><button type="button" class="bk-pick" data-sel="grp:' + esc(g.id) + '"><b>' + esc(g.label || "Untitled group") + "</b></button></td><td>"
            + (g.members.map(function (m) { var b = O.block(c.doc, m); return b ? '<span class="pill mute bk-chip">' + esc(b.label) + "</span>" : ""; }).join("") || '<span class="jd-hint">Nothing yet</span>')
            + "</td><td>" + (g.repeat === "stretch" ? "Once per stretch" : "Once") + (g.show === "last_round" ? ", last stretch only" : "") + "</td><td>" + I.whereChips(O.where(c.doc, "g:" + g.id)) + "</td>" + (api.library() ? "" : "<td>" + I.srcTag(c, g) + "</td>") + "</tr>";
        }).join("") || '<tr><td colspan="' + (api.library() ? 4 : 5) + '" class="jd-hint">No groups yet.</td></tr>') + "</tbody></table></div></div>";
    }

    function checksPanel(c) {
      var list = c.data.checks.filter(function (k) { return /^(blk|grp):/.test(k.sel || ""); });
      return '<div class="panel"><div class="panel-head"><div class="panel-title">Checks about blocks</div></div><div class="panel-body">' + U.checks(list, "Nothing to fix.") + "</div></div>";
    }

    function render() {
      var c = ctx();
      if (D.Conditions) D.Conditions.reconcile(); // a change here may have completed a chain of the graph
      if (!main) {
        el.classList.add("bk");
        el.innerHTML = '<div class="bk-main"></div><aside class="bk-insp panel" aria-label="Block inspector"><div class="panel-body"></div></aside>';
        main = el.querySelector(".bk-main");
        insp = el.querySelector(".bk-insp .panel-body");
      }
      U.paint(main, blocksTable(c) + groupsTable(c) + checksPanel(c));
      U.paint(insp, '<fieldset class="jd-fields"' + (api.readonly() ? " disabled" : "") + ">" + I.html(c, api.sel(), form) + "</fieldset>");
    }

    function select(sel) {
      form = null;
      api.select(sel);
      render();
    }

    // --- changes -----------------------------------------------------------------------------------

    function labelOf(id) { var b = O.block(api.doc(), id); return b ? b.label || "a block" : "a block"; }

    function change(label, fn, key) {
      api.commit(label, function () { fn(ctx()); }, key);
    }

    function deleteBlock(id) {
      var c = ctx(), b = O.block(c.doc, id), lost = b && O.orphaned(c, b);
      function go() {
        change("Delete block " + b.label, function (x) { O.deleteBlock(x, id); });
        if (isSel("blk", id)) api.select(null);
        api.say("Deleted block " + b.label);
        render();
      }
      if (lost) window.rcjConfirm("This removes the question “" + lost.label + "” and its rules from the scoring rules of every stage that uses them.", go, "Delete the block and its rules", { danger: true });
      else go();
    }

    function deleteGroup(id) {
      var g = O.group(api.doc(), id), name = g.label;
      change("Delete group " + name, function (x) { O.deleteGroup(x, id); });
      if (isSel("grp", id)) api.select(null);
      api.say("Deleted group " + name + ". Its blocks stay as blocks.");
      render();
    }

    function saveBlock() {
      var f = form, id = null;
      if (!f.label.trim()) { f.err = f.kind === "text" ? "Write the instruction." : "Give it a label."; return render(); }
      if (!api.library() && f.kind !== "text" && f.link === "__pick") { f.err = "Choose what it is linked to, or Not linked for now."; return render(); }
      change("Add block " + f.label.trim(), function (x) { id = O.addBlock(x, { kind: f.kind, label: f.label.trim(), link: f.kind === "text" ? "" : f.link }); });
      form = null;
      api.say("Added block " + f.label.trim() + ". It is on no page yet: place it on the Screen tab.");
      select({ t: "blk", id: id });
    }

    function saveGroup() {
      var f = form, id = null;
      if (!f.label.trim()) { f.err = "Give it a label."; return render(); }
      change("Add group " + f.label.trim(), function (x) { id = O.addGroup(x, { label: f.label.trim(), repeat: f.repeat, members: f.members }); });
      form = null;
      api.say("Added group " + f.label.trim());
      select({ t: "grp", id: id });
    }

    function onClick(e) {
      var pick = e.target.closest("[data-sel]"), chk = e.target.closest("[data-chk]"), a = e.target.closest("[data-act]");
      if (!el.contains(e.target)) return;
      if (a) return act(a);
      if (chk) return select(U.selOf(chk.dataset.chk));
      if (pick) select(U.selOf(pick.dataset.sel));
    }

    function act(a) {
      var id = a.dataset.id, g;
      switch (a.dataset.act) {
        case "new-block": form = { t: "block", kind: "checkbox", label: "", link: api.library() ? "" : "__pick", err: "" }; api.select(null); return render();
        case "new-group": form = { t: "group", label: "", repeat: "once", members: [], err: "" }; api.select(null); return render();
        case "nb-save": return saveBlock();
        case "ng-save": return saveGroup();
        case "nb-cancel": case "ng-cancel": form = null; return render();
        case "del-block": return deleteBlock(id);
        case "del-group": return deleteGroup(id);
        case "gm-up": case "gm-down": g = O.group(api.doc(), id);
          return change("Reorder " + g.label, function (x) { O.moveMember(O.group(x.doc, id), a.dataset.m, a.dataset.act === "gm-up" ? -1 : 1); });
        case "gm-del": g = O.group(api.doc(), id);
          return change("Take " + labelOf(a.dataset.m) + " out of " + g.label, function (x) { O.removeMember(x, O.group(x.doc, id), a.dataset.m); });
        case "goto-conditions": return api.setTab("conditions");
      }
    }

    // A text field typed in.
    function onInput(e) {
      var t = e.target, f = t.dataset.f, id = t.dataset.id;
      if (f === "nb-label") { form.label = t.value; form.err = ""; }
      else if (f === "ng-label") { form.label = t.value; form.err = ""; }
      else if (f === "b-label") change("Rename " + labelOf(id), function (x) { O.setLabel(x, O.block(x.doc, id), t.value); }, "label:" + id);
      else if (f === "g-label") change("Rename group " + O.group(api.doc(), id).label, function (x) { O.group(x.doc, id).label = t.value; }, "label:" + id);
    }

    // A select, radio or checkbox changed.
    function onChange(e) {
      var t = e.target, f = t.dataset.f, id = t.dataset.id, v = t.value, c = ctx(), b = O.block(c.doc, id), ch;
      if (!f) return;
      if (f === "nb-kind") { form.kind = v; form.link = api.library() || v === "text" ? "" : v === "yesno" ? "none" : "__pick"; form.err = ""; return render(); }
      if (f === "nb-link") { form.link = v; form.err = ""; return; }
      if (f === "ng-repeat") { form.repeat = v; return; }
      if (f === "ng-m") { form.members = form.members.filter(function (m) { return m !== id; }); if (t.checked) form.members.push(id); return; }
      if (f === "b-kind") return change("Make " + b.label + " a " + U.KIND[v].toLowerCase(), function (x) { O.setKind(x, O.block(x.doc, id), v); });
      if (f === "b-link") {
        ch = v === "none" ? null : c.data.choices.filter(function (k) { return k.key === v; })[0];
        return change(v === "" ? "Unlink " + b.label : "Link " + b.label + " to " + (ch ? ch.label : "nothing (a question)"), function (x) { O.applyLink(x, O.block(x.doc, id), v); });
      }
      if (f === "b-enter") return change("Change how " + b.label + " is entered", function (x) { O.block(x.doc, id).enter = v; });
      if (f === "b-points") return change("Points of the try under " + b.label, function (x) { var k = O.block(x.doc, id); if (t.checked) k.show_points = true; else delete k.show_points; });
      if (f === "g-repeat") return change("Repeat " + O.group(c.doc, id).label + " " + (v === "stretch" ? "per stretch" : "once"), function (x) { O.setRepeat(x, O.group(x.doc, id), v); });
      if (f === "g-show") return change("Show " + O.group(c.doc, id).label + (v === "always" ? " always" : " on the last stretch only"), function (x) { O.group(x.doc, id).show = v; });
      if (f === "g-add" && v) return change("Add " + labelOf(v) + " to " + O.group(c.doc, id).label, function (x) { O.addMember(x, O.group(x.doc, id), v); });
    }

    el.addEventListener("click", onClick);
    el.addEventListener("input", onInput);
    el.addEventListener("change", onChange);
    render();
    return {
      render: render,
      destroy: function () {
        el.removeEventListener("click", onClick);
        el.removeEventListener("input", onInput);
        el.removeEventListener("change", onChange);
        el.innerHTML = "";
      },
    };
  }

  D.Blocks = { mount: mount };
})();
