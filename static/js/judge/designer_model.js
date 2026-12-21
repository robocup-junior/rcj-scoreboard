/* The judge screen designer: the draft (the stage's screen document, version 2, and the controls of its
 * rule set) and its history, with Undo and Redo. No DOM here. The server (`designer_views`) is the
 * judge of what is valid and of the links an id names; this keeps the draft and its history. Every
 * tab changes the draft through `commit`. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var S = null;
  var COALESCE_MS = 2000;

  function clone(x) { return JSON.parse(JSON.stringify(x)); }

  function init(data) {
    S = {
      data: data,
      mode: data.mode || "stage", // "stage": a stage's screen; "library": a site library template
      doc: clone(data.bundle.screen),
      facts: data.facts ? clone(data.facts) : null, // library: what the template is called and matched on
      controls: {},
      stored: {}, // control id -> its `per` as the server stores it
      tokens: data.tokens,
      template: data.template || "", // stage: the Template pick list's value ("empty" or a template id); a library template has none
      sel: null, // {t: "blk"|"grp"|"tile"|"chip"|"node"|"np", id}
      past: [],
      future: [],
      rev: 0,
      problem: "", // the server refused the draft: a sentence
    };
    Object.keys(data.bundle.controls).forEach(function (cid) {
      var c = data.bundle.controls[cid];
      S.controls[cid] = {
        label: c.label, kind: "yesno", per: c.per, fills: c.fills || null, closes_later: !!c.closes_later,
      };
      S.stored[cid] = c.per;
    });
    S.savedSnap = snapshot();
    S.templateSaved = S.template;
    return S;
  }

  function state() { return S; }
  function snapshot() { return JSON.stringify({ doc: S.doc, controls: S.controls, facts: S.facts, template: S.template }); }
  function dirty() { return snapshot() !== S.savedSnap; }
  // `snap` is the draft as the request left: what was typed while it was out stays unsaved.
  function markSaved(tokens, snap) {
    var saved = JSON.parse(snap).controls, stored = {};
    S.tokens = tokens;
    S.savedSnap = snap;
    S.templateSaved = JSON.parse(snap).template;
    Object.keys(saved || {}).forEach(function (cid) { stored[cid] = cid in S.stored ? S.stored[cid] : saved[cid].per; });
    S.stored = stored;
  }

  // What the server is sent: the screen (its flows hold what happens when) and the registry of the
  // Yes/No questions. The server compiles the score actions of the flows into the rule set.
  function payload() {
    var controls = {};
    Object.keys(S.controls).forEach(function (cid) {
      var c = S.controls[cid];
      controls[cid] = { label: c.label, kind: "yesno", per: c.per };
    });
    if (S.mode === "library") return { layout: S.doc, facts: S.facts };
    var body = { layout: S.doc, controls: controls };
    if (S.template !== S.templateSaved) body.template = S.template; // only a changed template is sent: Save writes it
    return body;
  }

  // --- history: a change names itself; the same key typed within two seconds is one step -----------

  function commit(label, fn, key) {
    var before = snapshot();
    fn();
    if (snapshot() === before) return false;
    S.rev += 1;
    var last = S.past[S.past.length - 1], now = Date.now();
    if (key && last && last.key === key && now - last.t < COALESCE_MS) last.t = now;
    else S.past.push({ before: before, label: label, key: key, t: now });
    S.future = [];
    return true;
  }

  function restore(json) {
    var o = JSON.parse(json);
    S.doc = o.doc;
    S.controls = o.controls;
    S.facts = o.facts;
    S.template = o.template;
    S.rev += 1;
    var sel = S.sel;
    if (sel && ((sel.t === "blk" && !findBlock(sel.id)) || (sel.t === "grp" && !findGroup(sel.id)) || (sel.t === "chip" && !findChip(sel.id)))) S.sel = null;
  }

  function undo() {
    var h = S.past.pop();
    if (!h) return null;
    S.future.push({ before: snapshot(), label: h.label });
    restore(h.before);
    return h.label;
  }

  function redo() {
    var h = S.future.pop();
    if (!h) return null;
    S.past.push({ before: snapshot(), label: h.label });
    restore(h.before);
    return h.label;
  }

  function nextUndo() { return S.past.length ? S.past[S.past.length - 1].label : ""; }
  function nextRedo() { return S.future.length ? S.future[S.future.length - 1].label : ""; }

  // --- reading the draft --------------------------------------------------------------------------

  function findBlock(id) { return S.doc.blocks.filter(function (b) { return b.id === id; })[0] || null; }
  function findGroup(id) { return S.doc.groups.filter(function (g) { return g.id === id; })[0] || null; }
  function findChip(id) { return S.doc.chips.filter(function (c) { return c.id === id; })[0] || null; }

  // A fresh id for a block, group or control: `prefix`, an underscore and eight random base36 characters.
  // Stages add their own, and a score action shared by the stages names its blocks by id, so an id is
  // never a counter (two stages would both make `blk1`); the same id on two stages is the same thing.
  function newId(prefix) {
    for (;;) {
      var id = prefix + "_";
      while (id.length < prefix.length + 9) id += Math.floor(Math.random() * 36).toString(36);
      if (!findBlock(id) && !findGroup(id) && !findChip(id) && !S.controls[id]) return id;
    }
  }

  D.Model = {
    init: init, state: state, snapshot: snapshot, dirty: dirty, markSaved: markSaved, payload: payload,
    commit: commit, undo: undo, redo: redo, nextUndo: nextUndo, nextRedo: nextRedo,
    findBlock: findBlock, findGroup: findGroup, findChip: findChip, newId: newId,
  };
})();
