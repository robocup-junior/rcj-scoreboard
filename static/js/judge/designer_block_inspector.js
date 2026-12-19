/* The judge screen designer, Blocks tab: the inspector (right column) as HTML. `ctx = {api, doc,
 * controls, data}`; `ui.form` is the "New block" / "New group" form being filled in (session only).
 * The events are bound in designer_blocks.js. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var U = D.BlocksUI, O = D.BlockOps;
  var esc = U.esc, pill = U.pill, option = U.option, field = U.field, problem = U.problem;

  function srcTag(ctx, o) {
    if (ctx.api.library()) return "";
    return o.origin ? '<span class="pill accent">Added in this stage</span>' : '<span class="pill mute">' + "From template" + "</span>";
  }

  // Where it is drawn, as chips: "Scoring" or "Scoring · Tablet landscape, Phone".
  function whereChips(list) {
    if (!list.length) return '<span class="jd-hint">Not on any screen</span>';
    return list.map(function (w) {
      var all = w.devices.length === D.Layouts.DEVICES.length;
      return '<span class="pill mute bk-chip">' + esc(U.PAGE[w.page] + (all ? "" : " · " + w.devices.map(function (d) { return U.DEVICE[d]; }).join(", "))) + "</span>";
    }).join("");
  }

  // The words for what a block is linked to, in the table and under the select.
  function linkWords(ctx, b) {
    var c;
    if (b.kind === "text" || b.kind === "button") return "—";
    if (!b.link) return '<span class="pill warn">Not linked</span>';
    if (b.link.control) return "Nothing (a question)";
    c = O.choiceOf(ctx.data, b.link);
    if (!c) return esc(b.link.input || b.link.element_type || "?");
    return esc(c.label) + (b.link.element_type ? " (element type)" : "");
  }

  function linkNote(ctx, b) {
    var c;
    if (!b.link) return '<span class="jd-err">Not linked: it shows to the judge and fills nothing.</span>';
    if (b.link.control) return "A question: it fills no input. What happens to its answer is in the group's flow.";
    c = O.choiceOf(ctx.data, b.link);
    if (b.link.element_type) return "Element type <b>" + esc(c ? c.label : b.link.element_type) + "</b>, " + esc(c ? c.note : "") + ". The map builder puts it on the map.";
    return c ? "Rule input <b>" + esc(c.label) + "</b>, not on the map." : "";
  }

  // `value`: "" Not linked, "none" a question of its own, "__pick" nothing chosen yet, or a choice's key.
  function linkSelect(ctx, kind, value, attrs, extra) {
    var choices = O.choicesFor(ctx.data, kind), types = [], inputs = [], controls = [];
    function opt(c) { return option(c.key, c.label + (c.note ? " · " + c.note : ""), c.key === value); }
    choices.forEach(function (c) { (c.group === "types" ? types : c.group === "inputs" ? inputs : controls).push(opt(c)); });
    return '<select class="form-select" ' + attrs + ">"
      + (extra.pick ? option("__pick", "Choose what it is linked to…", value === "__pick", true) : "")
      + (kind === "yesno" ? option("none", "Nothing (a question)", value === "none") : "")
      + option("", "Not linked", value === "")
      + U.group("Element types on the map", types) + U.group("Rule inputs not on the map", inputs)
      + (value === "none" ? "" : U.group("Questions with rules", controls)) + "</select>";
  }

  function limitsText(ctx, link) {
    var input = link && link.input && ctx.data.bundle.inputs[link.input], f;
    if (!input) return "";
    f = link.field ? input.fields && input.fields[link.field] : input;
    if (!f) return "";
    return "Lowest " + (f.min == null ? "none" : f.min) + ", highest " + (f.max == null ? "none" : f.max);
  }

  function block(ctx, b) {
    var cid = O.controlOf(ctx, b), g = O.groupOf(ctx.doc, b.id), id = esc(b.id), out, entries = ctx.data.entries[b.kind] || [], limits;
    var F = D.Flow, uses = F.usesOfBlock(ctx.doc, b.id), grp = O.groupOf(ctx.doc, b.id);
    var kinds = U.KIND_ORDER.filter(function (k) { return k === b.kind || O.fits(ctx.data, k, b.link); });
    var linkValue = !b.link ? "" : b.link.control ? "none" : O.linkKey(b.link);
    out = '<h3 class="jd-h">' + esc(b.label || "Untitled block") + '</h3><div class="jd-pills">' + pill(U.KIND[b.kind]) + (cid ? pill("Question", "accent") : "") + (b.start_hidden ? pill("Hidden until a flow shows it") : "")
      + srcTag(ctx, b) + (b.kind !== "text" && b.kind !== "button" && !b.link && !ctx.api.library() ? pill("To do · Not linked", "warn") : "") + "</div>";
    out += field(b.kind === "text" ? "Text" : "Label", "bk-label", '<input class="form-control" id="bk-label" data-f="b-label" data-id="' + id + '" value="' + esc(b.label) + '" maxlength="' + U.LABEL_MAX + '">'
      + (b.label.trim() ? "" : problem("Give it " + (b.kind === "text" ? "text." : "a label."))));
    out += field("Kind", "bk-kind", '<select class="form-select" id="bk-kind" data-f="b-kind" data-id="' + id + '">'
      + kinds.map(function (k) { return option(k, U.KIND[k], k === b.kind); }).join("") + "</select>",
    "Only kinds the link still fits.");
    if (b.kind === "button") out += '<p class="jd-hint">A screen button scores nothing. A flow decides what its press does.</p>';
    if (b.kind !== "text") out += '<label class="form-check"><input type="checkbox" data-f="b-hidden" data-id="' + id + '"' + (b.start_hidden ? " checked" : "") + "> Hidden until a flow shows it</label>";
    if (b.kind !== "text" && b.kind !== "button") {
      if (!ctx.api.library()) out += field("Linked to", "bk-link", linkSelect(ctx, b.kind, linkValue, 'id="bk-link" data-f="b-link" data-id="' + id + '"', {}), linkNote(ctx, b));
      if (entries.length > 1 && !cid) {
        out += '<div class="jd-field"><span class="form-label">How the judge enters it</span>' + entries.map(function (e) {
          return '<label class="form-check"><input type="radio" name="bk-enter" data-f="b-enter" data-id="' + id + '" value="' + esc(e) + '"' + (b.enter === e ? " checked" : "") + "> " + (e === "buttons" ? "Yes / No buttons" : "Checkbox") + "</label>";
        }).join("") + "</div>";
      } else if (cid) {
        out += '<p class="jd-hint">Entered with Yes / No buttons: a question with rules needs both answers.</p>';
      }
      if (b.kind === "counter" && b.link && /lop$/.test(b.link.field || b.link.input || "")) {
        out += '<label class="form-check"><input type="checkbox" data-f="b-points" data-id="' + id + '"' + (b.show_points ? " checked" : "") + "> Show the points of the try under the stepper</label>";
      }
      limits = limitsText(ctx, b.link);
      if (limits) out += '<div class="jd-ro">' + esc(limits) + ' · <b>from the rules</b> · <a href="' + esc(ctx.data.urls.rules) + '">Change in the rules</a></div>';
    }
    out += "<h4>Where it is used</h4><div class=\"jd-field\"><div class=\"jd-hint\">On screen</div>" + whereChips(O.whereRef(ctx.doc, b.id))
      + (g ? '<div class="jd-hint">Part of the group <b>' + esc(g.label) + "</b>, " + esc(F.REPEAT_WORDS[F.repeatOf(ctx.doc, g.id)].toLowerCase()) + ". The group's tile draws it.</div>" : "");
    out += '<div class="jd-hint">' + (uses ? "Used by " + uses + " node" + (uses === 1 ? "" : "s") + " in flows. " : "Not used in a flow. ")
      + (grp ? '<button type="button" class="btn btn-link btn-sm p-0" data-act="open-flow" data-id="' + esc(grp.id) + '">Open the group\'s flow →</button>' : "") + "</div>";
    out += '</div><div class="jd-actions"><button type="button" class="btn btn-sm btn-outline-danger" data-act="del-block" data-id="' + id + '">Delete block</button></div>'
      + '<p class="jd-hint">' + (b.origin || ctx.api.library() ? "" : "The template keeps it: this changes this stage's copy only. ") + "Deleting it also removes it from its group and from every page.</p>";
    return out;
  }

  function groupInspector(ctx, g) {
    var F = D.Flow, id = esc(g.id), avail = ctx.doc.blocks.filter(function (b) { return !O.groupOf(ctx.doc, b.id); }), rules = F.ruleSentences(ctx, g.id);
    var out = '<h3 class="jd-h">' + esc(g.label || "Untitled group") + '</h3><div class="jd-pills">' + pill("Group") + srcTag(ctx, g) + "</div>";
    out += field("Label", "bk-g-label", '<input class="form-control" id="bk-g-label" data-f="g-label" data-id="' + id + '" value="' + esc(g.label) + '" maxlength="' + U.LABEL_MAX + '">'
      + (g.label.trim() ? "" : problem("Give it a label.")));
    out += '<div class="jd-field"><span class="form-label">Repeats and shows</span><div class="jd-ro">' + repeatCell(ctx, g) + '</div><div class="jd-hint">One place decides this: the Run flow.</div></div>';
    out += "<h4>Made of</h4>" + (g.members.map(function (m, i) {
      var b = O.block(ctx.doc, m);
      return b ? '<div class="bk-member"><span><b>' + esc(b.label) + "</b> <span class=\"jd-hint\">" + esc(U.KIND[b.kind]) + '</span></span><span class="bk-member-btns">'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="gm-up" data-id="' + id + '" data-m="' + esc(m) + '"' + (i ? "" : " disabled") + ' aria-label="Move ' + esc(b.label) + ' up">↑</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="gm-down" data-id="' + id + '" data-m="' + esc(m) + '"' + (i < g.members.length - 1 ? "" : " disabled") + ' aria-label="Move ' + esc(b.label) + ' down">↓</button>'
        + '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="gm-del" data-id="' + id + '" data-m="' + esc(m) + '" aria-label="Take ' + esc(b.label) + ' out of the group">✕</button></span></div>' : "";
    }).join("") || '<p class="jd-hint">No blocks yet.</p>');
    out += avail.length ? field("Add a block", "bk-g-add", '<select class="form-select" id="bk-g-add" data-f="g-add" data-id="' + id + '"><option value="">Choose a block…</option>'
      + avail.map(function (b) { return option(b.id, b.label + " · " + U.KIND[b.kind]); }).join("") + "</select>",
    "A block sits in one group. Adding it takes its own tiles off the pages: the group's tile draws it.") : '<p class="jd-hint">Every block is in a group already.</p>';
    out += "<h4>Rules</h4>" + (rules.some(function (r) { return r.score; }) && F.sharedText(ctx.data) ? '<p class="jd-hint jd-shared">' + esc(F.sharedText(ctx.data)) + "</p>" : "") + (rules.map(function (r) {
      return '<button type="button" class="jd-check" data-act="goto-node" data-key="' + id + '" data-id="' + esc(r.id) + '"><span>' + esc(r.text) + (r.score ? " " + pill("Changes scores", "warn") : "") + "</span></button>";
    }).join("") || '<p class="jd-hint">No rules yet. Open its flow to add some.</p>');
    out += "<h4>On screen</h4>" + whereChips(O.where(ctx.doc, "g:" + g.id));
    out += '<div class="jd-actions"><button type="button" class="btn btn-sm btn-outline-secondary" data-act="open-flow" data-id="' + id + '">Open its flow →</button>'
      + '<button type="button" class="btn btn-sm btn-outline-danger" data-act="del-group" data-id="' + id + '">Delete group</button></div>'
      + '<p class="jd-hint">Its blocks stay as blocks; they are not placed on a page again by themselves.</p>';
    return out;
  }

  // "Once per stretch · from the Run flow" with a link into the node that decides it (read only).
  function repeatCell(ctx, g) {
    var F = D.Flow, when = F.whenInfo(ctx, g.id), words = F.REPEAT_WORDS[F.repeatOf(ctx.doc, g.id)];
    return esc(words) + (when.cond ? " · when " + esc(when.text) : "") + ' <span class="jd-hint">· from the Run flow</span> '
      + (when.node ? '<button type="button" class="btn btn-link btn-sm p-0" data-act="goto-node" data-key="run" data-id="' + esc(when.node) + '">Select it</button>' : '<span class="jd-hint">· no step of the Run flow shows it</span>');
  }

  function newBlock(ctx, f) {
    var kinds = U.KIND_ORDER;
    return '<h3 class="jd-h">New block</h3><p class="jd-hint">' + (ctx.api.library() ? "Added to this template." : "Added to this stage only.") + '</p>'
      + field("Kind", "bk-n-kind", '<select class="form-select" id="bk-n-kind" data-f="nb-kind">' + kinds.map(function (k) { return option(k, U.KIND[k], k === f.kind); }).join("") + "</select>")
      + field(f.kind === "text" ? "Text" : "Label", "bk-n-label", '<input class="form-control" id="bk-n-label" data-f="nb-label" value="' + esc(f.label) + '" maxlength="' + U.LABEL_MAX + '">')
      + (f.kind === "button" ? '<p class="jd-hint">A screen button scores nothing. A flow decides what its press does.</p>' : "")
      + (f.kind === "text" ? "" : '<label class="form-check"><input type="checkbox" data-f="nb-hidden"' + (f.hidden ? " checked" : "") + "> Hidden until a flow shows it</label>")
      + (f.kind === "text" || f.kind === "button" || ctx.api.library() ? "" : field("Linked to", "bk-n-link", linkSelect(ctx, f.kind, f.link, 'id="bk-n-link" data-f="nb-link"', { pick: true }),
        f.kind === "yesno" ? "Nothing: a question for the judge that runs rules. Only a Yes/No block may fill nothing." : "A block can fill a rule input or an element type of the map."))
      + (f.err ? problem(f.err) : "")
      + '<div class="jd-actions"><button type="button" class="btn btn-primary btn-sm" data-act="nb-save">Add block</button><button type="button" class="btn btn-sm btn-outline-secondary" data-act="nb-cancel">Cancel</button></div>';
  }

  function newGroup(ctx, f) {
    var avail = ctx.doc.blocks.filter(function (b) { return !O.groupOf(ctx.doc, b.id); });
    return '<h3 class="jd-h">New group</h3><p class="jd-hint">A group is made of blocks and is placed on a page as one tile. It gets its own flow; the Run flow decides when it shows.</p>'
      + field("Label", "bk-ng-label", '<input class="form-control" id="bk-ng-label" data-f="ng-label" value="' + esc(f.label) + '" maxlength="' + U.LABEL_MAX + '">')
      + '<fieldset class="jd-field"><legend class="form-label">Made of</legend>' + (avail.map(function (b) {
        return '<label class="form-check"><input type="checkbox" data-f="ng-m" data-id="' + esc(b.id) + '"' + (f.members.indexOf(b.id) >= 0 ? " checked" : "") + "> " + esc(b.label) + ' <span class="jd-hint">' + esc(U.KIND[b.kind]) + "</span></label>";
      }).join("") || '<p class="jd-hint">Every block is in a group already.</p>') + "</fieldset>"
      + (f.err ? problem(f.err) : "")
      + '<div class="jd-actions"><button type="button" class="btn btn-primary btn-sm" data-act="ng-save">Add group</button><button type="button" class="btn btn-sm btn-outline-secondary" data-act="ng-cancel">Cancel</button></div>';
  }

  function intro() {
    return '<h3 class="jd-h">Blocks and groups</h3><p class="jd-hint">Blocks are what the judge fills in. Choose a block or a group to change it, or make a new one. Where they sit on the pages is set on the Screen tab.</p>'
      + '<div class="jd-actions"><button type="button" class="btn btn-sm btn-primary" data-act="new-block">+ New block</button><button type="button" class="btn btn-sm btn-outline-secondary" data-act="new-group">+ New group</button></div>';
  }

  D.BlockInspector = {
    srcTag: srcTag, whereChips: whereChips, linkWords: linkWords, repeatCell: repeatCell,
    html: function (ctx, sel, form) {
      var found;
      if (form && form.t === "block") return newBlock(ctx, form);
      if (form && form.t === "group") return newGroup(ctx, form);
      if (sel && sel.t === "blk" && (found = O.block(ctx.doc, sel.id))) return block(ctx, found);
      if (sel && sel.t === "grp" && (found = O.group(ctx.doc, sel.id))) return groupInspector(ctx, found);
      return intro();
    },
  };
})();
