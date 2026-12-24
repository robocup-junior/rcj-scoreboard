/* The judge screen designer, Blocks tab: the lists of blocks and of groups. A row opens in place to
 * its settings (designer_block_inspector.js); the selection says which row is open. Mounted by the shell:
 * `D.Blocks.mount(el, api)` returns `{render(), destroy()}`. Every change goes through
 * `api.commit(label, fn)`, so it is one step of Undo; the forms for a new block or group are
 * session state until Add. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var U = D.BlocksUI, O = D.BlockOps, I = D.BlockInspector;
  var esc = U.esc;

  function mount(el, api) {
    var form = null, main;

    function ctx() { return { api: api, doc: api.doc(), controls: api.controls(), data: api.data() }; }
    function isSel(t, id) { var s = api.sel(); return !!s && s.t === t && s.id === id; }

    // --- the lists: one row per block or group, the open one shows its settings in place ------------

    function head(key, open, name, parts) {
      return '<button type="button" class="bk-head" data-toggle="' + esc(key) + '" aria-expanded="' + open + '"><span class="bk-name">' + esc(name) + '</span>' + parts.join("") + "</button>";
    }

    function row(key, open, headHtml, bodyHtml) {
      return '<div class="bk-row' + (open ? " is-open" : "") + '" data-row="' + esc(key) + '">' + headHtml
        + (open ? '<fieldset class="jd-fields bk-body"' + (api.readonly() ? " disabled" : "") + ">" + bodyHtml + "</fieldset>" : "") + "</div>";
    }

    function part(html) { return '<span class="bk-part">' + html + "</span>"; }

    function panel(title, count, newAct, newLabel, rows, empty) {
      return '<div class="panel"><div class="panel-head"><div class="panel-title">' + title + ' <span class="muted">· ' + count + "</span></div>"
        + (newAct ? '<button type="button" class="btn btn-sm btn-primary" data-act="' + newAct + '"' + (api.readonly() ? " disabled" : "") + ">" + newLabel + "</button>" : "") + "</div>"
        + '<div class="bk-rows">' + (rows || '<p class="jd-hint bk-empty">' + empty + "</p>") + "</div></div>";
    }

    function blocksCard(c) {
      var rows = (form && form.t === "block" ? row("new-block", true, head("new-block", true, "New block", []), I.newBlock(c, form)) : "")
        + c.doc.blocks.map(function (b) {
          var key = "blk:" + b.id, open = isSel("blk", b.id), g = O.groupOf(c.doc, b.id), todo = U.unlinked(b, api.library());
          return row(key, open, head(key, open, b.label || "Untitled block", [part(esc(U.KIND[b.kind]) + (O.controlOf(c, b) ? " " + U.pill("Question", "accent") : "")),
            api.library() ? "" : part(I.linkWords(c, b)), g ? part("in " + esc(g.label)) : "", api.library() ? "" : part(I.srcTag(c, b)), todo ? part(U.pill("To do", "warn")) : ""]), I.block(c, b));
        }).join("");
      return panel("Blocks", c.doc.blocks.length, "new-block", "+ New block", rows, "No blocks yet.");
    }

    function groupsCard(c) {
      var F = D.Flow, rows = (form && form.t === "group" ? row("new-group", true, head("new-group", true, "New group", []), I.newGroup(c, form)) : "")
        + c.doc.groups.map(function (g) {
          var key = "grp:" + g.id, open = isSel("grp", g.id), n = g.members.length;
          return row(key, open, head(key, open, g.label || "Untitled group", [part(n + (n === 1 ? " block" : " blocks")), part(esc(F.REPEAT_WORDS[F.repeatOf(c.doc, g.id)])), api.library() ? "" : part(I.srcTag(c, g))]), I.group(c, g));
        }).join("");
      return panel("Groups", c.doc.groups.length, "new-group", "+ New group", rows, "No groups yet.");
    }

    // The Checks card is the shell's (D.Cards), docked under the lists.
    var shown = "", refocus = ""; // refocus: the row head to put the focus on after the next paint
    var later = false; // the next render waits for the click under way
    // A Check named a rule input no block reaches (selection "np"): the form for a new block starts linked to it.
    function formFor(c, input) {
      var ch = c.data.choices.filter(function (k) { return k.link.input === input && !k.link.field; })[0];
      var kind = (ch && U.KIND_ORDER.filter(function (k) { return (c.data.fits[k] || []).indexOf(ch.what) >= 0; })[0]) || "checkbox";
      return { t: "block", kind: kind, label: ch ? ch.title : "", link: ch ? ch.key : "__pick", hidden: false, err: "" };
    }

    function render() {
      if (later) return U.afterClick(render);
      var c = ctx(), s = api.sel(), key, open, held = document.activeElement;
      if (s && s.t === "np") { form = formFor(c, s.id); api.select(null); s = null; } // paint on: the tab may not be built yet
      if (held && main && main.contains(held) && held.dataset.toggle) refocus = held.dataset.toggle; // the repaint replaces the head the organizer is on
      if (form && s) form = null; // a Check or a tile picked something else: the unsaved form goes
      key = form ? "new-" + form.t : s ? s.t + ":" + s.id : "";
      if (!main) {
        el.classList.add("bk");
        el.innerHTML = '<div class="bk-main"></div><div class="bk-foot" data-jd-cards></div>';
        main = el.querySelector(".bk-main");
      }
      U.paint(main, blocksCard(c) + groupsCard(c));
      D.Cards.dock();
      if (refocus) {
        var head = main.querySelector('[data-toggle="' + CSS.escape(refocus) + '"]');
        if (head && !(form && form.err)) head.focus({ preventScroll: true });
        refocus = "";
      }
      open = key && main.querySelector('[data-row="' + CSS.escape(key) + '"]');
      if (key !== shown && open && open.offsetParent) {
        shown = key;
        open.scrollIntoView({ block: "nearest" });
        if (form) { var first = open.querySelector("input[data-f]"); if (first) first.focus({ preventScroll: true }); }
      } else if (!key) shown = "";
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

    // " Removes N score actions from <stages> too.", or "": the other stages on the rule set lose them as well.
    function sharedLoss(fn) {
      var others = D.Flow.sharedWith(api.data()), n = others.length ? D.Flow.scoreActsLost(api.doc(), fn) : 0;
      return n ? " Removes " + n + " score action" + (n === 1 ? "" : "s") + " from " + others.join(", ") + " too." : "";
    }

    function deleteBlock(id) {
      var c = ctx(), b = O.block(c.doc, id), lost = b && O.orphaned(c, b);
      function go() {
        change("Delete block " + b.label, function (x) { O.deleteBlock(x, id); });
        if (isSel("blk", id)) api.select(null);
        api.say("Deleted block " + b.label);
        render();
      }
      var shared = sharedLoss(function (d) { D.Flow.removeBlockRefs(d, id); });
      if (lost || shared) window.rcjConfirm((lost ? "Flows use “" + lost.label + "”: " + lost.uses + " node" + (lost.uses === 1 ? "" : "s") + " that read or change it go with it, and so do their links." : "") + shared, go, "Delete the block and its nodes", { danger: true });
      else go();
    }

    function deleteGroup(id) {
      var g = O.group(api.doc(), id), name = g.label, uses = D.Flow.usesOfGroup(api.doc(), id);
      function go() {
        change("Delete group " + name, function (x) { O.deleteGroup(x, id); });
        if (isSel("grp", id)) api.select(null);
        api.say("Deleted group " + name + ". Its blocks stay as blocks.");
        render();
      }
      var shared = sharedLoss(function (d) { D.Flow.removeGroupRefs(d, id); });
      if (uses || shared) window.rcjConfirm((uses ? "The group's flow (" + uses + " node" + (uses === 1 ? "" : "s") + ") is deleted with it, and the steps that show it. Its blocks stay." : "") + shared, go, "Delete the group and its flow", { danger: true });
      else go();
    }

    function saveBlock() {
      var f = form, id = null;
      if (!f.label.trim()) { f.err = f.kind === "text" ? "Write the instruction." : "Give it a label."; return render(); }
      if (!api.library() && f.kind !== "text" && f.kind !== "button" && f.link === "__pick") { f.err = "Choose what it is linked to, or Not linked for now."; return render(); }
      change("Add block " + f.label.trim(), function (x) { id = O.addBlock(x, { kind: f.kind, label: f.label.trim(), link: f.kind === "text" || f.kind === "button" ? "" : f.link, hidden: f.hidden }); });
      form = null;
      api.say("Added block " + f.label.trim() + ". It is on no page yet: place it on the Screen tab.");
      refocus = "blk:" + id;
      select({ t: "blk", id: id });
    }

    function saveGroup() {
      var f = form, id = null;
      if (!f.label.trim()) { f.err = "Give it a label."; return render(); }
      change("Add group " + f.label.trim(), function (x) { id = O.addGroup(x, { label: f.label.trim(), members: f.members }); });
      form = null;
      api.say("Added group " + f.label.trim());
      refocus = "grp:" + id;
      select({ t: "grp", id: id });
    }

    function onClick(e) {
      var t = e.target.closest("[data-toggle]"), a = e.target.closest("[data-act]");
      if (!el.contains(e.target)) return;
      if (a) return act(a);
      if (t) {
        var open = t.getAttribute("aria-expanded") === "true";
        if (form && t.dataset.toggle.indexOf("new-") === 0) { form = null; return render(); }
        form = null;
        select(open ? null : U.selOf(t.dataset.toggle));
      }
    }

    function act(a) {
      var id = a.dataset.id, g;
      switch (a.dataset.act) {
        case "new-block": form = { t: "block", kind: "checkbox", label: "", link: api.library() ? "" : "__pick", hidden: false, err: "" }; api.select(null); return render();
        case "new-group": form = { t: "group", label: "", members: [], err: "" }; api.select(null); return render();
        case "nb-save": return saveBlock();
        case "ng-save": return saveGroup();
        case "nb-cancel": case "ng-cancel": form = null; return render();
        case "del-block": return deleteBlock(id);
        case "del-group": return deleteGroup(id);
        case "gm-up": case "gm-down": return moveMember(id, a.dataset.m, a.dataset.act);
        case "gm-del": return takeOut(id, a.dataset.m);
        case "open-flow": return api.select({ t: "flow", id: id });
        case "goto-node": return api.select({ t: "node", id: a.dataset.key + ":" + id });
      }
    }

    function memberControl(id, rest) { return main.querySelector('[data-id="' + CSS.escape(id) + '"]' + rest); }

    // Reordering keeps the focus on the arrow pressed (its pair at either end) and says where the block went.
    function moveMember(id, m, act) {
      change("Reorder " + O.group(api.doc(), id).label, function (x) { O.moveMember(O.group(x.doc, id), m, act === "gm-up" ? -1 : 1); });
      var g = O.group(api.doc(), id), sel = '[data-m="' + CSS.escape(m) + '"][data-act="';
      var n = memberControl(id, sel + act + '"]:not([disabled])') || memberControl(id, sel + (act === "gm-up" ? "gm-down" : "gm-up") + '"]');
      if (n) n.focus();
      api.say(labelOf(m) + " is now " + (g.members.indexOf(m) + 1) + " of " + g.members.length + " in " + g.label + ".");
    }

    function takeOut(id, m) {
      var g = O.group(api.doc(), id), i = g.members.indexOf(m), said = "Took " + labelOf(m) + " out of " + g.label + ".";
      change("Take " + labelOf(m) + " out of " + g.label, function (x) { O.removeMember(x, O.group(x.doc, id), m); });
      var rest = main.querySelectorAll('[data-act="gm-del"][data-id="' + CSS.escape(id) + '"]');
      var n = rest[i] || rest[i - 1] || memberControl(id, '[data-f="g-add"]');
      if (n) n.focus();
      api.say(said);
    }

    // A composition ends as the focus leaves, too: the text is taken now, the list drawn after the click.
    function onComposed(e) {
      later = true;
      try { onInput(e); } finally { later = false; }
    }

    // A text field typed in.
    function onInput(e) {
      if (e.isComposing) return; // drawing again would break the composition: compositionend takes the text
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
      if (f === "nb-kind") { form.kind = v; form.link = api.library() || v === "text" || v === "button" ? "" : v === "yesno" ? "none" : "__pick"; form.err = ""; return render(); }
      if (f === "nb-link") { form.link = v; form.err = ""; return; }
      if (f === "ng-m") { form.members = form.members.filter(function (m) { return m !== id; }); if (t.checked) form.members.push(id); return; }
      if (f === "b-kind") return change("Make " + b.label + " a " + U.KIND[v].toLowerCase(), function (x) { O.setKind(x, O.block(x.doc, id), v); });
      if (f === "b-link") {
        ch = v === "none" ? null : c.data.choices.filter(function (k) { return k.key === v; })[0];
        return change(v === "" ? "Unlink " + b.label : "Link " + b.label + " to " + (ch ? ch.label : "nothing (a question)"), function (x) { O.applyLink(x, O.block(x.doc, id), v); });
      }
      if (f === "b-enter") return change("Change how " + b.label + " is entered", function (x) { O.block(x.doc, id).enter = v; });
      if (f === "b-points") return change("Points of the try under " + b.label, function (x) { var k = O.block(x.doc, id); if (t.checked) k.show_points = true; else delete k.show_points; });
      if (f === "b-hidden") return change((t.checked ? "Hide " : "Show ") + b.label + " at first", function (x) { O.setHidden(O.block(x.doc, id), t.checked); });
      if (f === "nb-hidden") { form.hidden = t.checked; return; }
      if (f === "g-add" && v) return change("Add " + labelOf(v) + " to " + O.group(c.doc, id).label, function (x) { O.addMember(x, O.group(x.doc, id), v); });
    }

    el.addEventListener("click", onClick);
    el.addEventListener("input", onInput);
    el.addEventListener("compositionend", onComposed);
    el.addEventListener("change", onChange);
    render();
    return {
      render: render,
      destroy: function () {
        el.removeEventListener("click", onClick);
        el.removeEventListener("input", onInput);
        el.removeEventListener("compositionend", onComposed);
        el.removeEventListener("change", onChange);
        el.innerHTML = "";
      },
    };
  }

  D.Blocks = { mount: mount };
})();
