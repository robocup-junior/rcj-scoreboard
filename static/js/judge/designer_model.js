/* The judge screen designer: the draft (the stage's screen and the controls of its rule set) and
 * what can be done to it, with Undo and Redo. No DOM here. The server (`designer_views`) is the
 * judge of what is valid and of the links an id names; this keeps the draft and its history. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var S = null;
  var COALESCE_MS = 2000;

  function clone(x) { return JSON.parse(JSON.stringify(x)); }

  function init(data) {
    S = {
      data: data,
      layout: clone(data.bundle.screen),
      controls: {},
      stored: {}, // question id -> its `per` as the server stores it
      tokens: data.tokens,
      sel: null,
      adding: null, // {page, section, kind, label, link, error}: the add element form
      past: [],
      future: [],
      rev: 0,
      problem: "", // the server refused the draft: a sentence
    };
    Object.keys(data.bundle.controls).forEach(function (cid) {
      var c = data.bundle.controls[cid];
      S.controls[cid] = {
        label: c.label, kind: "yesno", per: c.per, fills: c.fills || null,
        closes_later: !!c.closes_later, rules: D.Rules.flatten(c.when, data.rule_targets),
      };
      S.stored[cid] = c.per;
    });
    S.savedSnap = snapshot();
    return S;
  }

  function state() { return S; }
  function snapshot() { return JSON.stringify({ layout: S.layout, controls: S.controls }); }
  function dirty() { return snapshot() !== S.savedSnap; }
  // `snap` is the draft as the request left: what was typed while it was out stays unsaved.
  function markSaved(tokens, snap) {
    var saved = JSON.parse(snap).controls, stored = {};
    S.tokens = tokens;
    S.savedSnap = snap;
    Object.keys(saved).forEach(function (cid) { stored[cid] = cid in S.stored ? S.stored[cid] : saved[cid].per; });
    S.stored = stored;
  }

  // What the server is sent: the screen and the controls as the rule set stores them.
  function payload() {
    var controls = {};
    Object.keys(S.controls).forEach(function (cid) {
      var c = S.controls[cid];
      controls[cid] = { label: c.label, kind: "yesno", per: c.per, when: D.Rules.compile(c.rules, S.data.rule_targets) };
    });
    return { layout: S.layout, controls: controls };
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
    S.layout = o.layout;
    S.controls = o.controls;
    S.rev += 1;
    if (S.sel && S.sel.t === "el" && !findEl(S.sel.id)) S.sel = null;
    S.adding = null;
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

  function findEl(id) {
    return S.layout.elements.filter(function (e) { return e.id === id; })[0] || null;
  }

  function findChip(id) {
    return S.layout.chips.filter(function (c) { return c.id === id; })[0] || null;
  }

  // Every section of the Start and Scoring pages (the Review page lists what Scoring holds).
  function sections() {
    var out = [];
    ["start", "scoring", "review"].forEach(function (page) {
      S.layout.pages[page].sections.forEach(function (s) { out.push({ page: page, id: s.id, name: s.name, show: s.show, ref: s }); });
    });
    return out;
  }

  function findSection(id, page) {
    var all = sections().filter(function (s) { return s.id === id; });
    return all.filter(function (s) { return s.page === page; })[0] || all[0] || null;
  }

  function elementsOf(page, section) {
    return S.layout.elements.filter(function (e) { return e.page === page && e.section === section; });
  }

  function controlOf(el) {
    return el && el.link && el.link.control && S.controls[el.link.control] ? el.link.control : null;
  }

  function linkKey(link) {
    return link ? [link.input || "", link.field || "", link.control || "", link.element_type || ""].join("|") : "";
  }

  function choice(key) {
    return S.data.choices.filter(function (c) { return c.key === key; })[0] || null;
  }

  // The choices an element of `kind` may link to (or, with "chip", a map chip).
  function choicesFor(kind) {
    var fits = kind === "chip" ? ["type", "ticks"] : S.data.fits[kind] || [];
    return S.data.choices.filter(function (c) { return fits.indexOf(c.what) >= 0; });
  }

  function scoresOf(cid) {
    var c = S.controls[cid];
    return !!c && c.rules.some(function (r) { return r.op !== "advance"; });
  }

  // How many elements show this control (the question shows once per section it is in).
  function usedBy(cid, except) {
    return S.layout.elements.filter(function (e) { return e.id !== except && e.link && e.link.control === cid; });
  }

  // A control that goes when its last element does: not the rules' own, not another stage's.
  function removable(cid) { return S.data.kept.indexOf(cid) < 0; }

  function newId(prefix) {
    for (var n = 1; ; n++) {
      var id = prefix + n;
      if (!findEl(id) && !S.controls[id]) return id;
    }
  }

  // --- changing the draft -------------------------------------------------------------------------

  // Where a question is asked decides its `per` only until the server stores it: it keeps the stored
  // `per` of a question that exists whatever is posted (clean_controls), so the draft does too, and
  // the rule targets the screen offers are the ones a Save accepts.
  function perFor(page, sectionId, cid) {
    if (cid in S.stored) return S.stored[cid];
    var sec = findSection(sectionId, page);
    return S.data.rounds.length && page === "scoring" && sec && sec.show === "always" ? "round" : "run";
  }

  function makeControl(el) {
    var cid = S.controls[el.id] ? newId("ctl_") : el.id;
    S.controls[cid] = { label: el.label || "Question", kind: "yesno", per: perFor(el.page, el.section, cid), fills: null, closes_later: false, rules: [] };
    return cid;
  }

  function prune() {
    Object.keys(S.controls).forEach(function (cid) {
      if (removable(cid) && !usedBy(cid).length) delete S.controls[cid];
    });
  }

  // A control with rules that goes when this element does: what the confirm names.
  function orphaned(el) {
    var cid = controlOf(el);
    return cid && removable(cid) && !usedBy(cid, el.id).length && S.controls[cid].rules.length ? S.controls[cid] : null;
  }

  function applyLink(el, key) {
    if (key === "none") {
      el.link = { control: makeControl(el) };
      el.enter = "buttons";
    } else if (key === "") {
      el.link = null;
    } else {
      var c = choice(key);
      if (!c) return;
      el.link = clone(c.link);
      if (c.what === "control") el.enter = "buttons";
    }
    prune();
  }

  function setLink(id, key) {
    commit("link of " + findEl(id).label, function () { applyLink(findEl(id), key); });
  }

  function setLabel(id, text) {
    commit("label", function () {
      var el = findEl(id), cid = controlOf(el);
      el.label = text;
      if (cid) S.controls[cid].label = text.trim() || S.controls[cid].label;
    }, "label:" + id);
  }

  function setEnter(id, enter) { commit("how it is entered", function () { findEl(id).enter = enter; }); }

  function setShowPoints(id, on) {
    commit("points per try", function () { if (on) findEl(id).show_points = true; else delete findEl(id).show_points; });
  }

  function move(id, step) {
    commit("order", function () {
      var el = findEl(id), all = S.layout.elements;
      var mates = elementsOf(el.page, el.section), at = mates.indexOf(el), other = mates[at + step];
      if (!other) return;
      var i = all.indexOf(el), j = all.indexOf(other);
      all[i] = other;
      all[j] = el;
    });
  }

  function moveTo(id, page, section) {
    commit("place", function () {
      var el = findEl(id);
      S.layout.elements.splice(S.layout.elements.indexOf(el), 1);
      el.page = page;
      el.section = section;
      if (el.link && el.link.control) S.controls[el.link.control].per = perFor(page, section, el.link.control);
      S.layout.elements.push(el);
    });
  }

  function remove(id) {
    commit("remove " + findEl(id).label, function () {
      S.layout.elements.splice(S.layout.elements.indexOf(findEl(id)), 1);
      prune();
    });
  }

  function addElement(spec) {
    var id = null;
    commit("add " + (spec.label || "an element"), function () {
      id = spec.link === "none" ? newId("ctl_") : newId("el_");
      var el = { id: id, page: spec.page, section: spec.section, kind: spec.kind, label: spec.label, enter: S.data.entries[spec.kind][0], link: null };
      S.layout.elements.push(el);
      if (spec.kind !== "text" && spec.link) applyLink(el, spec.link);
    });
    return id;
  }

  function setSection(page, id, patch) {
    commit("section", function () {
      var s = findSection(id, page);
      if (patch.name !== undefined) s.ref.name = patch.name;
      if (patch.show !== undefined) s.ref.show = patch.show;
    }, patch.name !== undefined ? "section:" + id : "");
  }

  function addSection(page) {
    var id = null;
    commit("add a section", function () {
      for (var n = 1; sections().some(function (s) { return s.id === "sec_" + n; }); n++);
      id = "sec_" + n;
      S.layout.pages[page].sections.push({ id: id, name: "Section " + n, show: "always" });
    });
    return id;
  }

  // The element types of the stage's map that no chip taps yet: the judge's map shows a chip's own type only.
  function chipless() {
    var used = S.layout.chips.map(function (c) { return linkKey(c.link); });
    return S.data.choices.filter(function (c) { return c.group === "types" && c.what === "type" && used.indexOf(c.key) < 0; });
  }

  function addChip(key) {
    var id = null, c = choice(key);
    commit("add a map chip", function () {
      for (var n = 1; findChip("chip_" + n); n++);
      id = "chip_" + n;
      S.layout.chips.push({ id: id, label: c.title, link: clone(c.link) });
    });
    return id;
  }

  function setChip(id, patch) {
    commit("map chip", function () {
      var c = findChip(id);
      if (patch.label !== undefined) c.label = patch.label;
      if (patch.link !== undefined) c.link = patch.link ? clone(choice(patch.link).link) : null;
    }, patch.label !== undefined ? "chip:" + id : "");
  }

  // --- control rules ------------------------------------------------------------------------------

  // What a rule of this question may change: a field of a round only on a per-round question.
  function targetsFor(cid) {
    return S.data.rule_targets.filter(function (t) { return !t.per_round_only || S.controls[cid].per === "round"; });
  }

  function addRule(cid) {
    commit("rule", function () {
      S.controls[cid].rules.push({ id: D.Rules.newId(), is: true, op: "advance", input: "", field: null, n: "" });
    });
  }

  function setRule(cid, rid, patch) {
    var key = patch.n !== undefined ? "rule:" + rid : "";
    commit("rule", function () {
      var row = S.controls[cid].rules.filter(function (r) { return r.id === rid; })[0];
      if (patch.target !== undefined) {
        var parts = patch.target.split("|");
        row.input = parts[0];
        row.field = parts[1] || null;
      }
      ["is", "op", "n"].forEach(function (k) { if (patch[k] !== undefined) row[k] = patch[k]; });
      var first = targetsFor(cid)[0];
      if (row.op !== "advance" && !row.input && first) {
        row.input = first.input;
        row.field = first.field || null;
        if (row.n === "") row.n = "1";
      }
    }, key);
  }

  function delRule(cid, rid) {
    commit("rule", function () {
      S.controls[cid].rules = S.controls[cid].rules.filter(function (r) { return r.id !== rid; });
    });
  }

  D.Model = {
    init: init, state: state, snapshot: snapshot, dirty: dirty, markSaved: markSaved, payload: payload,
    commit: commit, undo: undo, redo: redo, nextUndo: nextUndo, nextRedo: nextRedo,
    findEl: findEl, findChip: findChip, sections: sections, findSection: findSection, elementsOf: elementsOf,
    controlOf: controlOf, linkKey: linkKey, choice: choice, choicesFor: choicesFor, scoresOf: scoresOf,
    usedBy: usedBy, removable: removable, orphaned: orphaned, setLink: setLink, setLabel: setLabel,
    setEnter: setEnter, setShowPoints: setShowPoints, move: move, moveTo: moveTo, remove: remove,
    addElement: addElement, addSection: addSection, addChip: addChip, chipless: chipless, setSection: setSection, setChip: setChip, addRule: addRule, targetsFor: targetsFor, setRule: setRule,
    delRule: delRule,
  };
})();
