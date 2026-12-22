/* The judge screen designer, Blocks tab: what can be done to the blocks and groups of the draft. No
 * DOM. Every function that changes something takes `ctx = {api, doc, controls, data}` and runs inside
 * `api.commit`, so one organizer's action is one step of Undo. A change keeps the tile arrangements
 * valid (D.Layouts): a block or group that goes takes its tiles, a group whose members change is
 * fitted to its new limits. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});

  function clone(x) { return JSON.parse(JSON.stringify(x)); }
  var block = D.Flow.block, group = D.Flow.group, groupOf = D.Flow.groupOf;

  // The same string as the server's `link_key`: a link to an element type is that type alone.
  function linkKey(link) {
    if (!link) return "";
    if (link.element_type) return "|||" + link.element_type;
    return [link.input || "", link.field || "", link.control || "", ""].join("|");
  }

  function choiceOf(data, link) {
    var key = linkKey(link);
    return data.choices.filter(function (c) { return c.key === key; })[0] || null;
  }

  function fitsChoice(data, kind, c) {
    if (kind === "chip") return c.what === "type" || c.what === "ticks"; // screen.fits(None, ...): a map chip takes an element type or a map-entered input
    return (data.fits[kind] || []).indexOf(c.what) >= 0 && (c.what !== "type" || (c.kinds || []).indexOf(kind) >= 0);
  }

  // The links a block of `kind` is offered.
  function choicesFor(data, kind) {
    return data.choices.filter(function (c) { return fitsChoice(data, kind, c); });
  }

  function setChipLink(ctx, id, key) {
    var chip = ctx.doc.chips.filter(function (c) { return c.id === id; })[0], c = ctx.data.choices.filter(function (x) { return x.key === key; })[0];
    if (chip && (key === "" || (c && fitsChoice(ctx.data, "chip", c)))) chip.link = key === "" ? null : clone(c.link);
  }

  // Does `link` still suit a block of `kind`? (No link suits every kind.) A control of this draft the
  // server has not answered for yet is still a control.
  function fits(data, kind, link) {
    if (!link) return true;
    if (link.control) return kind === "yesno";
    var c = choiceOf(data, link);
    return !!c && fitsChoice(data, kind, c);
  }

  // How a block of `kind` is entered: the server's list, or buttons for a kind it does not list (a screen button).
  function entriesOf(data, kind) { return (data.entries && data.entries[kind]) || ["buttons"]; }

  // `per` of a question the block asks: read from the Run flow (the server derives the same).
  function inferPer(doc, bid) { return D.Flow.perOf(doc, bid); }

  function removable(ctx, cid) { return ctx.data.kept.indexOf(cid) < 0; }

  function usedBy(doc, cid, exceptId) {
    return doc.blocks.filter(function (b) { return b.id !== exceptId && b.link && b.link.control === cid; });
  }

  // A control that goes when its last block does: not the rules' own, not another stage's.
  function prune(ctx, cids, exceptId) {
    cids.forEach(function (cid) {
      if (cid && ctx.controls[cid] && removable(ctx, cid) && !usedBy(ctx.doc, cid, exceptId).length) delete ctx.controls[cid];
    });
  }

  // The control a yes/no block would ask, when nothing else is its question: a new one of its own.
  function ensureControl(ctx, b) {
    var cid = ctx.api.newId("ctl");
    ctx.controls[cid] = { label: b.label.trim() || "Question", kind: "yesno", per: inferPer(ctx.doc, b.id), fills: null, closes_later: false };
    return cid;
  }

  function controlOf(ctx, b) {
    return b && b.link && b.link.control && ctx.controls[b.link.control] ? b.link.control : null;
  }

  // `key`: "" (Not linked), "none" (a question of its own, kinds yesno) or a choice's key.
  function applyLink(ctx, b, key) {
    var old = controlOf(ctx, b), c;
    if (key === "none") {
      if (old) return;
      b.link = { control: ensureControl(ctx, b) };
    } else if (key === "") {
      b.link = null;
    } else {
      c = ctx.data.choices.filter(function (x) { return x.key === key; })[0];
      if (!c) return;
      b.link = clone(c.link);
    }
    if (b.link && b.link.control) b.enter = "buttons";
    else if (entriesOf(ctx.data, b.kind).indexOf(b.enter) < 0) b.enter = entriesOf(ctx.data, b.kind)[0];
    if (old && !(b.link && b.link.control === old)) prune(ctx, [old], b.id);
  }

  function refit(ctx, ref) {
    D.Layouts.fitRef(ctx.doc, ref, ctx.data.bundle.tiles);
  }

  // Tiles of a block's kind or of a group's members changed their limits.
  function refitBlock(ctx, b) {
    var g = groupOf(ctx.doc, b.id);
    refit(ctx, "b:" + b.id);
    if (g) refit(ctx, "g:" + g.id);
  }

  function setLabel(ctx, b, text) {
    var cid = controlOf(ctx, b);
    b.label = text;
    if (cid && text.trim()) ctx.controls[cid].label = text.trim();
  }

  function setKind(ctx, b, kind) {
    b.kind = kind;
    if (entriesOf(ctx.data, kind).indexOf(b.enter) < 0) b.enter = entriesOf(ctx.data, kind)[0];
    if (kind !== "counter") delete b.show_points;
    if (kind === "text") delete b.start_hidden;
    if (kind === "button" || kind === "text") b.link = null;
    refitBlock(ctx, b);
  }

  function addBlock(ctx, spec) {
    var b = { id: ctx.api.newId("blk"), kind: spec.kind, label: spec.label, enter: entriesOf(ctx.data, spec.kind)[0], link: null, origin: "stage" };
    if (ctx.api.library()) delete b.origin; // a template's blocks are all the template's
    if (spec.hidden && spec.kind !== "text") b.start_hidden = true;
    ctx.doc.blocks.push(b);
    if (spec.kind !== "text" && spec.kind !== "button" && spec.link) applyLink(ctx, b, spec.link);
    return b.id;
  }

  // The block, its tiles, its place in a group and (when nothing else asks it) its control go.
  function deleteBlock(ctx, id) {
    var b = block(ctx.doc, id), cid = controlOf(ctx, b);
    ctx.doc.groups.forEach(function (g) { g.members = g.members.filter(function (m) { return m !== id; }); });
    D.Flow.removeBlockRefs(ctx.doc, id); // the nodes that read or change it go with it
    D.Layouts.removeRef(ctx.doc, "b:" + id);
    ctx.doc.blocks.splice(ctx.doc.blocks.indexOf(b), 1);
    prune(ctx, [cid], id);
  }

  // What deleting `b` takes with it that a flow uses: `{label, uses}` for the confirm, or null.
  function orphaned(ctx, b) {
    var uses = D.Flow.usesOfBlock(ctx.doc, b.id);
    return uses ? { label: b.label, uses: uses } : null;
  }

  function setHidden(b, on) { if (on) b.start_hidden = true; else delete b.start_hidden; }

  function addGroup(ctx, spec) {
    var g = { id: ctx.api.newId("grp"), label: spec.label, members: [], origin: "stage" };
    if (ctx.api.library()) delete g.origin;
    ctx.doc.groups.push(g);
    D.Flow.ensureFlow(ctx.doc, g.id); // a group has its own flow
    (spec.members || []).forEach(function (m) { addMember(ctx, g, m); });
    return g.id;
  }

  // A block sits in one group; its own tiles go (the group's tile draws it from now on).
  function addMember(ctx, g, bid) {
    if (!block(ctx.doc, bid) || groupOf(ctx.doc, bid)) return;
    g.members.push(bid);
    D.Layouts.removeRef(ctx.doc, "b:" + bid);
    refit(ctx, "g:" + g.id);
  }

  // The block stays a block, on no page: nothing places it for the organizer.
  function removeMember(ctx, g, bid) {
    g.members = g.members.filter(function (m) { return m !== bid; });
  }

  function moveMember(g, bid, step) {
    var i = g.members.indexOf(bid), j = i + step, m;
    if (i < 0 || j < 0 || j >= g.members.length) return;
    m = g.members[i];
    g.members[i] = g.members[j];
    g.members[j] = m;
  }

  function deleteGroup(ctx, id) {
    D.Flow.removeGroupRefs(ctx.doc, id); // its flow and the steps that show or switch to it
    D.Layouts.removeRef(ctx.doc, "g:" + id);
    ctx.doc.groups.splice(ctx.doc.groups.indexOf(group(ctx.doc, id)), 1);
  }

  // --- where a block or group is drawn ------------------------------------------------------------

  // [{page, devices: ["land", ...]}]: a device without an arrangement stacks the landscape one.
  function where(doc, ref) {
    var out = [];
    D.Layouts.PAGES.forEach(function (page) {
      var land = D.Layouts.arrangement(doc, page, "land"), devices = D.Layouts.DEVICES.filter(function (device) {
        var arr = D.Layouts.arrangement(doc, page, device) || land;
        return !!arr && !!D.Layouts.find(arr, ref);
      });
      if (devices.length) out.push({ page: page, devices: devices });
    });
    return out;
  }

  function whereRef(doc, bid) {
    var g = groupOf(doc, bid);
    return where(doc, g ? "g:" + g.id : "b:" + bid);
  }

  D.BlockOps = {
    block: block, group: group, groupOf: groupOf, linkKey: linkKey, choiceOf: choiceOf, choicesFor: choicesFor, fits: fits, setChipLink: setChipLink,
    inferPer: inferPer, controlOf: controlOf, usedBy: usedBy, applyLink: applyLink, setLabel: setLabel, setKind: setKind,
    addBlock: addBlock, deleteBlock: deleteBlock, orphaned: orphaned, addGroup: addGroup, addMember: addMember,
    removeMember: removeMember, moveMember: moveMember, deleteGroup: deleteGroup, setHidden: setHidden, entriesOf: entriesOf,
    where: where, whereRef: whereRef,
  };
})();
