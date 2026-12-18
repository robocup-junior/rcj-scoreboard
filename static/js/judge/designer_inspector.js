/* The judge screen designer: the docked inspector (never a pop-up). It shows what can be set for
 * the selected region of the preview, an element, a map chip, a section or a fixed part, and for a
 * Yes/No question that fills nothing, its rules. Changes go to D.Model; `hooks` (from designer.js)
 * redraw: `changed(full)` after a change (full: draw this panel again), `select(sel)`. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var M, R, hooks, root;
  var PAGE = { start: "Start", scoring: "Scoring", review: "Review and sign" };
  var KIND = { checkbox: "Checkbox", counter: "Counter", yesno: "Yes/No question", text: "Instruction text", list: "List of victims" };

  var esc = window.RCJJudge.util.esc;

  function pill(text, tone) { return '<span class="pill ' + (tone || "mute") + '">' + esc(text) + "</span>"; }

  function option(value, label, selected, disabled) {
    return '<option value="' + esc(value) + '"' + (selected ? " selected" : "") + (disabled ? " disabled" : "") + ">" + esc(label) + "</option>";
  }

  function group(label, items) {
    return items.length ? '<optgroup label="' + esc(label) + '">' + items.join("") + "</optgroup>" : "";
  }

  function field(label, id, control, hint) {
    return '<div class="jd-field"><label class="form-label" for="' + id + '">' + label + "</label>" + control + (hint ? '<div class="jd-hint">' + hint + "</div>" : "") + "</div>";
  }

  function problem(text) { return '<div class="jd-err" role="alert">' + esc(text) + "</div>"; }

  // The link choices an element of `kind` is offered, grouped as the spec says (D110).
  function linkOptions(kind, current, extra) {
    var choices = M.choicesFor(kind), key = M.linkKey(current);
    var inputs = choices.filter(function (c) { return c.group === "inputs"; });
    var types = choices.filter(function (c) { return c.group === "types"; });
    var controls = choices.filter(function (c) { return c.group === "controls"; });
    function opts(list) {
      return list.map(function (c) { return option(c.key, c.label + (c.note ? " · " + c.note : ""), c.key === key); });
    }
    return (extra && extra.pick ? option("__pick", "Choose what it is linked to…", !!extra.pickSelected, true) : "")
      + (extra && extra.none ? option("none", "Nothing: a question with rules", !!extra.noneSelected) : "")
      + (extra && extra.notLinked ? option("", "Not linked", !current, true) : "")
      + group("Element types on the map", opts(types))
      + group("Rule inputs not on the map", opts(inputs))
      + group("Questions with rules", opts(controls));
  }

  function limitsText(link) {
    var b = M.state().data.bundle, input = link && link.input && b.inputs[link.input], f, lo, hi;
    if (!input) return "";
    f = link.field ? input.fields[link.field] : input;
    if (!f) return "";
    lo = f.min; hi = f.max;
    return "Lowest " + (lo == null ? "none" : lo) + ", highest " + (hi == null ? "none" : hi);
  }

  function linkNote(el) {
    var link = el.link, data = M.state().data, c;
    if (!link) {
      return el.kind === "yesno"
        ? "Not linked: it shows to the judge and fills nothing. Use it as a question with rules, or link it to a rule input."
        : "Not linked: it shows to the judge and fills nothing. Choose what it is linked to.";
    }
    c = M.choice(M.linkKey(link));
    if (link.control) return "A question with rules: it fills no input. Its rules are kept with the scoring rules.";
    return c ? "Rule input <b>" + esc(c.label) + "</b>, not on the map." : "";
  }

  // --- rules of a control -------------------------------------------------------------------------

  function targetSelect(rule, extra) {
    var targets = M.targetsFor(extra.cid), key = rule.input ? R.targetKey({ input: rule.input, field: rule.field }) : "";
    return '<select class="form-select" data-f="rule-target" data-c="' + extra.cid + '" data-r="' + rule.id + '" aria-label="What it changes">'
      + option("", "Choose…", !key, true)
      + targets.map(function (t) { return option(R.targetKey(t), t.label, R.targetKey(t) === key); }).join("") + "</select>";
  }

  function ruleRow(cid, rule) {
    var targets = M.state().data.rule_targets, bad = R.problem(rule, targets);
    var ids = 'data-c="' + cid + '" data-r="' + rule.id + '"';
    var number = '<input class="form-control jd-num" type="text" inputmode="numeric" value="' + esc(rule.n) + '" data-f="rule-n" ' + ids + ' aria-label="Number">';
    var detail = rule.op === "add" ? "Add " + number + " to " + targetSelect(rule, { cid: cid })
      : rule.op === "at_least" ? "Raise " + targetSelect(rule, { cid: cid }) + " to at least " + number
        : rule.op === "set" ? "Set " + targetSelect(rule, { cid: cid }) + " to " + number : "";
    return '<div class="jd-rule"><div class="jd-rule-top">When <b>' + esc(M.state().controls[cid].label) + "</b> is "
      + '<select class="form-select" data-f="rule-is" ' + ids + ' aria-label="Answer">' + option("yes", "Yes", rule.is) + option("no", "No", !rule.is) + "</select>"
      + '<button type="button" class="btn btn-sm" data-act="rule-del" ' + ids + ' aria-label="Remove this rule">✕</button></div>'
      + '<select class="form-select" data-f="rule-op" ' + ids + ' aria-label="What happens">'
      + option("advance", "→ Advance to the next round", rule.op === "advance") + option("add", "→ Add a number to an input", rule.op === "add") + option("at_least", "→ Raise an input to at least a number", rule.op === "at_least") + option("set", "→ Set an input to a number", rule.op === "set") + "</select>"
      + (detail ? '<div class="jd-rule-detail">' + detail + "</div>" : "")
      + (rule.op !== "advance" ? '<div>' + pill("Changes scores", "warn") + "</div>" : "")
      + (bad ? problem(bad) : "") + "</div>";
  }

  function rulesBlock(cid) {
    var data = M.state().data, c = M.state().controls[cid];
    return "<h4>Rules</h4>"
      + (data.shared > 1 ? '<p class="jd-hint">' + pill("Shared by " + data.shared + " stages", "mute") + " The rules of a question belong to the scoring rules; saving a change that affects scores asks you to re-score each stage.</p>" : "")
      + (c.rules.length ? c.rules.map(function (r) { return ruleRow(cid, r); }).join("") : '<p class="jd-hint">No rules. This question only records the answer.</p>')
      + '<button type="button" class="btn btn-sm" data-act="rule-add" data-c="' + cid + '">+ Add a rule</button>';
  }

  // --- the regions --------------------------------------------------------------------------------

  function sectionOptions(el) {
    return M.sections().map(function (s) {
      var v = s.page + "/" + s.id;
      return option(v, PAGE[s.page] + " · " + s.name, s.page === el.page && s.id === el.section);
    }).join("");
  }

  function element(el) {
    var cid = M.controlOf(el), controlNeeded = el.kind === "yesno" && !el.link;
    var pills = pill(KIND[el.kind]) + (cid ? pill("Question with rules", "accent") : "")
      + (cid && M.scoresOf(cid) ? pill("Changes scores", "warn") : "")
      + (el.kind !== "text" && !el.link ? pill("To do · Not linked", "warn") : "");
    var out = '<h3 class="jd-h">' + esc(el.label || "Untitled element") + '</h3><div class="jd-pills">' + pills + "</div>";
    out += field(el.kind === "text" ? "Text" : "Label", "jd-label",
      '<input class="form-control" id="jd-label" data-f="label" data-e="' + esc(el.id) + '" value="' + esc(el.label) + '" maxlength="200">'
      + (el.label.trim() ? "" : problem("Must fix: give it " + (el.kind === "text" ? "text" : "a label") + ".")));
    if (el.kind !== "text") {
      var extra = el.kind === "yesno" ? { none: !cid, notLinked: true } : { notLinked: true };
      out += field("Linked to", "jd-link",
        '<select class="form-select" id="jd-link" data-f="link" data-e="' + esc(el.id) + '">' + linkOptions(el.kind, el.link, extra) + "</select>", linkNote(el));
      if (controlNeeded) out += '<button type="button" class="btn btn-sm" data-act="use-control" data-e="' + esc(el.id) + '">Use as a question with rules</button>';
      var entries = M.state().data.entries[el.kind] || [];
      if (entries.length > 1 && !cid) {
        out += '<div class="jd-field"><span class="form-label">How the judge enters it</span>' + entries.map(function (e) {
          return '<label class="form-check"><input type="radio" name="jd-enter" data-f="enter" data-e="' + esc(el.id) + '" value="' + e + '"' + (el.enter === e ? " checked" : "") + "> " + (e === "buttons" ? "Yes / No buttons" : "Checkbox") + "</label>";
        }).join("") + "</div>";
      } else if (cid) {
        out += '<p class="jd-hint">Entered with Yes / No buttons: a question with rules needs both answers.</p>';
      }
      if (el.kind === "counter" && el.link && /lop$/.test(el.link.field || el.link.input || "")) {
        out += '<label class="form-check"><input type="checkbox" data-f="points" data-e="' + esc(el.id) + '"' + (el.show_points ? " checked" : "") + "> Show the points of the try under the stepper</label>";
      }
      var limits = limitsText(el.link);
      if (limits) out += '<div class="jd-ro">' + esc(limits) + ' · <b>from the rules</b> · <a href="' + esc(M.state().data.urls.rules) + '">Change in the rules</a></div>';
      if (cid) out += rulesBlock(cid);
    }
    out += "<h4>Place</h4>" + field("Page and place", "jd-place", '<select class="form-select" id="jd-place" data-f="place" data-e="' + esc(el.id) + '">' + sectionOptions(el) + "</select>");
    out += '<div class="jd-actions"><button type="button" class="btn btn-sm" data-act="up" data-e="' + esc(el.id) + '">Move up</button>'
      + '<button type="button" class="btn btn-sm" data-act="down" data-e="' + esc(el.id) + '">Move down</button>'
      + '<button type="button" class="btn btn-sm btn-outline-danger" data-act="remove" data-e="' + esc(el.id) + '">Remove from the page</button></div>';
    return out;
  }

  function chip(c) {
    var key = M.linkKey(c.link), choice = key ? M.choice(key) : null;
    var out = '<h3 class="jd-h">' + esc(c.label || "Map chip") + '</h3><div class="jd-pills">' + pill("Tapped on the map") + (c.link ? "" : pill("To do · Not linked", "warn")) + "</div>";
    out += field("Label", "jd-chip-label", '<input class="form-control" id="jd-chip-label" data-f="chip-label" data-c="' + esc(c.id) + '" value="' + esc(c.label) + '" maxlength="200">');
    out += field("Linked to", "jd-chip-link", '<select class="form-select" id="jd-chip-link" data-f="chip-link" data-c="' + esc(c.id) + '">' + linkOptions("chip", c.link, { notLinked: true }) + "</select>",
      choice ? esc(choice.label) + (choice.note ? " · " + esc(choice.note) : "") : "Not linked: taps on this chip fill nothing.");
    out += '<p><a href="' + esc(M.state().data.urls.elements) + '">This stage\'s element types are made in the map builder →</a></p>';
    return out;
  }

  function fixedRegion(name) {
    var F = (window.RCJJudge && window.RCJJudge.Renderer && window.RCJJudge.Renderer.FIXED) || {}, f = F[name] || { title: "Fixed part", why: "" };
    return '<h3 class="jd-h">' + esc(f.title) + '</h3><div class="jd-pills">' + pill("Fixed") + "</div><p>" + esc(f.why) + "</p>"
      + (/clock/.test(name) ? '<p><a href="' + esc(M.state().data.urls.rules) + '">Change in the rules</a></p>' : "")
      + '<p class="jd-hint">Nothing here can be changed on this screen.</p>';
  }

  function addForm() {
    var a = M.state().adding, sec = M.findSection(a.section, a.page), kinds = ["checkbox", "counter", "yesno", "text"];
    var out = '<h3 class="jd-h">Add an element</h3><p class="jd-hint">To ' + esc(PAGE[a.page]) + " · " + esc(sec.name) + "</p>";
    out += field("Kind", "jd-a-kind", '<select class="form-select" id="jd-a-kind" data-f="a-kind">' + kinds.map(function (k) { return option(k, KIND[k], a.kind === k); }).join("") + "</select>");
    out += field(a.kind === "text" ? "Text" : "Label", "jd-a-label", '<input class="form-control" id="jd-a-label" data-f="a-label" value="' + esc(a.label) + '" maxlength="200">');
    if (a.kind !== "text") {
      var extra = a.kind === "yesno" ? { none: true, noneSelected: a.link === "none" } : { pick: true, pickSelected: a.link === "__pick" };
      var chosen = a.link && a.link !== "none" && a.link !== "__pick" ? M.choice(a.link).link : null;
      out += field("Linked to", "jd-a-link", '<select class="form-select" id="jd-a-link" data-f="a-link">' + linkOptions(a.kind, chosen, extra) + "</select>",
        a.kind === "yesno" ? "Nothing: a question for the judge that runs rules. Only a Yes/No question may fill nothing." : "A counter and a checkbox must be linked to a rule input.");
    }
    return out + (a.error ? problem(a.error) : "")
      + '<div class="jd-actions"><button type="button" class="btn btn-primary btn-sm" data-act="a-save">Add element</button><button type="button" class="btn btn-sm" data-act="a-cancel">Cancel</button></div>';
  }

  function section(s) {
    var count = M.elementsOf(s.page, s.id).length;
    if (M.state().adding) return addForm();
    return '<h3 class="jd-h">' + esc(s.name) + '</h3><div class="jd-pills">' + pill(PAGE[s.page] + " page") + pill(count + " element" + (count === 1 ? "" : "s")) + "</div>"
      + field("Name", "jd-sec-name", '<input class="form-control" id="jd-sec-name" data-f="sec-name" data-p="' + s.page + '" data-s="' + esc(s.id) + '" value="' + esc(s.name) + '" maxlength="120">')
      + field("Show", "jd-sec-show", '<select class="form-select" id="jd-sec-show" data-f="sec-show" data-p="' + s.page + '" data-s="' + esc(s.id) + '">'
        + option("always", "Always", s.show === "always") + option("last_round", "Only in the last round", s.show === "last_round") + "</select>")
      + '<button type="button" class="btn btn-primary btn-sm" data-act="a-open" data-p="' + s.page + '" data-s="' + esc(s.id) + '">+ Add element</button>';
  }

  // A rule input on no page (Not placed): what it is and how to put it on a page.
  function notPlaced(id) {
    var data = M.state().data, item = data.todos.inputs.filter(function (i) { return i.id === id; })[0];
    if (!item) return "<h3 class=\"jd-h\">On a page now</h3><p>This input is on a page already.</p>";
    var links = M.choicesFor("counter").concat(M.choicesFor("checkbox"), M.choicesFor("list")).filter(function (c) { return c.group === "inputs" && c.link.input === id; });
    var out = '<h3 class="jd-h">' + esc(item.label) + '</h3><div class="jd-pills">' + pill("To do", "warn") + "</div>";
    if (!links.length) {
      return out + "<p>This input is filled by elements on the map, and the stage has no element type for it, so it is 0 for every run.</p>"
        + '<p><a href="' + esc(data.urls.elements) + '">Make an element type for it →</a></p>';
    }
    var np = M.state().np || (M.state().np = {}), pick = np[id] || {};
    var secs = M.sections().filter(function (s) { return s.page !== "review"; });
    if (!secs.length) return out + '<p>On no page, and the screen has no section to put it in. Use “Add a section” under Checks first.</p>';
    return out + "<p>On no page, so the judge cannot enter it.</p>"
      + field("Add to", "jd-np-sec", '<select class="form-select" id="jd-np-sec" data-f="np-sec">' + secs.map(function (s) { return option(s.page + "/" + s.id, PAGE[s.page] + " · " + s.name, (s.page + "/" + s.id) === pick.sec); }).join("") + "</select>")
      + (links.length > 1 ? field("As", "jd-np-link", '<select class="form-select" id="jd-np-link" data-f="np-link">' + links.map(function (c) { return option(c.key, c.label, c.key === pick.link); }).join("") + "</select>") : "")
      + '<button type="button" class="btn btn-primary btn-sm" data-act="np-add" data-i="' + esc(id) + '">Add to the page</button>';
  }

  function html() {
    var S = M.state(), sel = S.sel, found;
    if (!sel) return '<h3 class="jd-h">Nothing selected</h3><p class="jd-hint">Choose a part of the preview to change it. Dashed outlines can be changed; grey dotted ones are fixed. <kbd>Esc</kbd> clears.</p>';
    if (sel.t === "el") return (found = M.findEl(sel.id)) ? element(found) : "";
    if (sel.t === "chip") return (found = M.findChip(sel.id)) ? chip(found) : "";
    if (sel.t === "fixed") return fixedRegion(sel.id);
    if (sel.t === "np") return notPlaced(sel.id);
    if (sel.t === "sec" || sel.t === "add") return (found = M.findSection(sel.id, sel.page)) ? section(found) : "";
    return "";
  }

  // --- events -------------------------------------------------------------------------------------

  function splitPlace(v) { var i = v.indexOf("/"); return [v.slice(0, i), v.slice(i + 1)]; }

  // A text field changed: the draft changes; the panel keeps its focus (full false).
  function onInput(t) {
    var f = t.dataset.f, S = M.state();
    if (f === "label") M.setLabel(t.dataset.e, t.value);
    else if (f === "chip-label") M.setChip(t.dataset.c, { label: t.value });
    else if (f === "sec-name") M.setSection(t.dataset.p, t.dataset.s, { name: t.value });
    else if (f === "rule-n") M.setRule(t.dataset.c, t.dataset.r, { n: t.value });
    else if (f === "a-label") { S.adding.label = t.value; return; }
    else return;
    hooks.changed(false);
  }

  function onChange(t) {
    var f = t.dataset.f, S = M.state(), v = t.value, el = t.dataset.e && M.findEl(t.dataset.e);
    if (f === "link") return setLink(el, v);
    if (f === "enter") M.setEnter(el.id, v);
    else if (f === "points") M.setShowPoints(el.id, t.checked);
    else if (f === "place") M.moveTo(el.id, splitPlace(v)[0], splitPlace(v)[1]);
    else if (f === "chip-link") M.setChip(t.dataset.c, { link: v });
    else if (f === "sec-show") M.setSection(t.dataset.p, t.dataset.s, { show: v });
    else if (f === "rule-is") M.setRule(t.dataset.c, t.dataset.r, { is: v === "yes" });
    else if (f === "rule-op") M.setRule(t.dataset.c, t.dataset.r, { op: v });
    else if (f === "rule-target") M.setRule(t.dataset.c, t.dataset.r, { target: v });
    else if (f === "a-kind") { S.adding.kind = v; S.adding.link = v === "yesno" ? "none" : "__pick"; S.adding.error = ""; }
    else if (f === "a-link") S.adding.link = v;
    else if (f === "np-sec" || f === "np-link") { var np = S.np || (S.np = {}), id = S.sel.id; np[id] = np[id] || {}; np[id][f === "np-sec" ? "sec" : "link"] = v; return; }
    else return;
    hooks.changed(true);
  }

  // Relinking may drop a question that has rules: say so first.
  function setLink(el, key) {
    var cid = M.controlOf(el), next = key && key !== "none" ? M.choice(key) : null;
    var lost = !(next && next.link.control === cid) && M.orphaned(el);
    function go() { M.setLink(el.id, key); hooks.changed(true); }
    if (lost) window.rcjConfirm("This removes the question “" + lost.label + "” and its rules from the scoring rules of every stage that uses them.", go, "Remove the question", { danger: true });
    else go();
  }

  function onClick(t) {
    var act = t.dataset.act, S = M.state(), el = t.dataset.e && M.findEl(t.dataset.e);
    if (!act) return;
    if (act === "rule-add") M.addRule(t.dataset.c);
    else if (act === "rule-del") M.delRule(t.dataset.c, t.dataset.r);
    else if (act === "use-control") M.setLink(el.id, "none");
    else if (act === "up" || act === "down") M.move(el.id, act === "up" ? -1 : 1);
    else if (act === "remove") {
      var lost = M.orphaned(el);
      function go() { S.sel = null; M.remove(el.id); hooks.changed(true); }
      if (lost) window.rcjConfirm("This removes the question “" + lost.label + "” and its rules from the scoring rules of every stage that uses them.", go, "Remove the question", { danger: true });
      else go();
      return;
    } else if (act === "a-open") { S.sel = { t: "sec", id: t.dataset.s, page: t.dataset.p }; S.adding = { page: t.dataset.p, section: t.dataset.s, kind: "checkbox", label: "", link: "__pick", error: "" }; hooks.select(S.sel, true); return; }
    else if (act === "a-cancel") { S.adding = null; }
    else if (act === "a-save") return addSaved();
    else if (act === "np-add") return addNotPlaced(t.dataset.i);
    else return;
    hooks.changed(true);
  }

  function addSaved() {
    var S = M.state(), a = S.adding;
    if (!a.label.trim()) { a.error = a.kind === "text" ? "Write the instruction." : "Give it a label."; return hooks.changed(true); }
    if (a.kind !== "text" && a.link === "__pick") { a.error = "Choose what it is linked to."; return hooks.changed(true); }
    var id = M.addElement({ page: a.page, section: a.section, kind: a.kind, label: a.label.trim(), link: a.kind === "text" ? "" : a.link });
    S.adding = null;
    S.sel = { t: "el", id: id };
    hooks.changed(true);
  }

  function addNotPlaced(input) {
    var S = M.state(), pick = (S.np || {})[input] || {};
    var links = M.choicesFor("counter").concat(M.choicesFor("checkbox"), M.choicesFor("list")).filter(function (c) { return c.group === "inputs" && c.link.input === input; });
    var link = links.filter(function (c) { return c.key === pick.link; })[0] || links[0];
    var secs = M.sections().filter(function (s) { return s.page !== "review"; });
    if (!secs.length) return;
    var place = splitPlace(pick.sec || secs[0].page + "/" + secs[0].id);
    var kind = link.what === "number" ? "counter" : link.what === "added" ? "list" : "checkbox";
    var id = M.addElement({ page: place[0], section: place[1], kind: kind, label: link.title, link: link.key });
    S.sel = { t: "el", id: id };
    hooks.changed(true);
  }

  function bind(el, h) {
    M = D.Model; R = D.Rules; root = el; hooks = h;
    el.addEventListener("input", function (e) { if (e.target.dataset && e.target.dataset.f && e.target.type !== "radio" && e.target.type !== "checkbox" && e.target.tagName !== "SELECT") onInput(e.target); });
    el.addEventListener("change", function (e) { if (e.target.dataset && e.target.dataset.f) onChange(e.target); });
    el.addEventListener("click", function (e) { var b = e.target.closest("[data-act]"); if (b && el.contains(b)) onClick(b); });
  }

  D.Inspector = { bind: bind, html: html };
})();
