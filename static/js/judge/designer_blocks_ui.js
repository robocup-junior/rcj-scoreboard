/* The judge screen designer, Blocks and Flow tabs: the small pieces of HTML both draw with
 * (fields, pills, option lists) and `paint`, which redraws a panel without taking the focus from the
 * field the organizer is typing in. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var esc = window.RCJJudge.util.esc;

  var PAGE = { start: "Start", scoring: "Scoring", review: "Review and sign" };
  var DEVICE = { land: "Tablet landscape", port: "Tablet portrait", phone: "Phone" };
  var KIND = { checkbox: "Checkbox", counter: "Counter", yesno: "Yes/No question", list: "List", text: "Instruction text", button: "Screen button" };
  var KIND_ORDER = ["checkbox", "counter", "yesno", "list", "button", "text"];
  var LEVEL = { must: ["danger", "Must fix"], todo: ["warn", "To do"], note: ["mute", "Note"] };
  var LABEL_MAX = 200; // screen.LABEL_MAX on the server

  function pill(text, tone) { return '<span class="pill ' + (tone || "mute") + '">' + esc(text) + "</span>"; }

  function levelPill(level) { return pill(LEVEL[level][1], LEVEL[level][0]); }

  // A block that fills nothing and is no plain text or button: the To do "Not linked" (a library template has no links to make).
  function unlinked(b, library) { return b.kind !== "text" && b.kind !== "button" && !b.link && !library; }

  function option(value, label, selected, disabled) {
    return '<option value="' + esc(value) + '"' + (selected ? " selected" : "") + (disabled ? " disabled" : "") + ">" + esc(label) + "</option>";
  }

  function group(label, items) {
    return items.length ? '<optgroup label="' + esc(label) + '">' + items.join("") + "</optgroup>" : "";
  }

  function field(label, id, control, hint) {
    return '<div class="jd-field"><label class="form-label" for="' + esc(id) + '">' + esc(label) + "</label>" + control + (hint ? '<div class="jd-hint">' + hint + "</div>" : "") + "</div>";
  }

  function problem(text) { return '<div class="jd-err" role="alert">' + esc(text) + "</div>"; }

  // Run `fn` once the press under way has had its click: a redraw during it would replace the button
  // under the pointer, and the click would be lost. A mouse is still down when a field's blur reports
  // its change; a tap's mouse events all come in one task after the pointer is up.
  var down = false, waiting = [];
  function released() {
    down = false;
    waiting.splice(0).forEach(function (fn) { setTimeout(fn, 0); });
  }
  document.addEventListener("pointerdown", function () { down = true; }, true);
  document.addEventListener("pointerup", released, true);
  document.addEventListener("pointercancel", released, true);
  function afterClick(fn) {
    if (down) waiting.push(fn);
    else setTimeout(fn, 0);
  }

  // Put `html` in `box`. Nothing is touched when it is what is there already; otherwise the field
  // (`data-f`) or button (`data-act`) the organizer is on, found again by its `data-id`, keeps focus and caret.
  function paint(box, html) {
    if (box.__html === html) return;
    var a = document.activeElement, keep = null;
    if (a && box.contains(a) && a.dataset && (a.dataset.f || a.dataset.act)) {
      keep = { f: a.dataset.f, act: a.dataset.act, m: a.dataset.m, id: a.dataset.id || "", name: a.name || "", value: a.type === "radio" ? a.value : null };
      try { keep.s = a.selectionStart; keep.e = a.selectionEnd; } catch (e) { keep.s = null; }
    }
    box.innerHTML = html;
    box.__html = html;
    if (!keep) return;
    var found = Array.prototype.filter.call(box.querySelectorAll(keep.f ? "[data-f]" : "[data-act]"), function (n) {
      return n.dataset.f === keep.f && n.dataset.act === keep.act && n.dataset.m === keep.m && (n.dataset.id || "") === keep.id && (keep.value === null || n.value === keep.value);
    })[0];
    if (!found) return;
    found.focus();
    if (keep.s !== null && keep.s !== undefined) { try { found.setSelectionRange(keep.s, keep.e); } catch (e) { /* not a text field */ } }
  }

  // Rows of Must fix / To do / Note; a row with a `sel` is a button that selects what it names.
  function checks(list, empty) {
    return (list.map(function (c) {
      var p = levelPill(c.level);
      return c.sel
        ? '<button type="button" class="jd-check" data-chk="' + esc(c.sel) + '">' + p + "<span>" + esc(c.text) + "</span></button>"
        : '<div class="jd-check">' + p + "<span>" + esc(c.text) + "</span></div>";
    }).join("")) || '<p class="jd-hint">' + esc(empty) + "</p>";
  }

  // `blk:x` -> {t: "blk", id: "x"}
  function selOf(text) {
    var i = text.indexOf(":");
    return { t: text.slice(0, i), id: text.slice(i + 1) };
  }

  D.BlocksUI = {
    PAGE: PAGE, DEVICE: DEVICE, KIND: KIND, KIND_ORDER: KIND_ORDER, LABEL_MAX: LABEL_MAX,
    esc: esc, pill: pill, levelPill: levelPill, LEVEL: LEVEL, unlinked: unlinked, option: option, group: group, field: field, problem: problem,
    paint: paint, afterClick: afterClick, checks: checks, selOf: selOf,
  };
})();
