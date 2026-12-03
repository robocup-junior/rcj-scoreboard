// The pick list (core.web.widgets.PickList): the one entity chooser of the app.
//
// Markup it works on: a container [data-picklist] with rows [data-pl-row] (each holds one
// checkbox, or one radio in single mode) and, optionally, nested groups [data-pl-group] >
// [data-pl-head] (a heading with an optional tick [data-pl-tick] and a count [data-pl-n]). The
// widget renders exactly this; a page with its own markup (a table body, a list of draggable
// rows) can opt in the same way.
//
// Single mode (radio rows): the browser keeps one pick; the arrow keys move it. The radio with
// value "" is the "none" row: it does not count, and Clear picks it (no Clear without one).
//
// It adds: a search box, "n of m" in each heading, the footer "n selected - Clear", and it never
// moves a row. Group tick, per container (data-group):
//   all    ticks every row of the group that the search leaves shown (heading tick = filter "all SE teams")
//   value  the heading checkbox is itself a value (it carries a name); rows below a ticked
//          heading are greyed "via <heading>" and keep whatever they stored
// Options: data-pl-no-clear (hide Clear), data-noun ("selected" by default), data-noun-one (the
// same for one: "team selected"; default data-noun).
//
// Events (bubbling from the container):
//   picklist:change  detail {root, name, values, count}   once after any tick, group tick, Clear, set()
//   The native "change" still fires for a tick the user makes on a row, but a group tick and
//   Clear set their rows silently and fire picklist:change once: listen to that on grouped lists.
// API: container.picklist = {values(), set(array), clear(), refresh()}; window.RCJPickList.init(root)
// sets up lists added later (init is idempotent), RCJPickList.initAll() scans the document.
(function () {
  "use strict";

  var BOX = 'input[type="checkbox"], input[type="radio"]';
  var NAMED = 'input[type="checkbox"][name], input[type="radio"][name]';
  function boxOf(row) { return row.querySelector(BOX); }
  function isPick(b) { return b.checked && b.value !== ""; }

  function setup(root) {
    if (root.picklist) return root.picklist;
    var mode = root.getAttribute("data-group") || "all";
    var noun = root.getAttribute("data-noun") || "selected";
    var nounOne = root.getAttribute("data-noun-one") || noun;
    var rows = Array.prototype.slice.call(root.querySelectorAll("[data-pl-row]")).filter(boxOf);
    var groups = Array.prototype.slice.call(root.querySelectorAll("[data-pl-group]"));
    if (!rows.length) return null;
    var noneBox = root.querySelector('[data-pl-row] input[type="radio"][value=""]');
    var single = !!root.querySelector('[data-pl-row] input[type="radio"]');

    // Tools go above the list (above the table-wrap when the rows are a table body); a popover
    // in a table cell keeps them in its panel.
    var table = root.closest("[data-pl-popover]") ? null : root.closest("table");
    var anchor = table ? table.closest(".table-wrap") || table : root;
    var tools = document.createElement("div");
    tools.className = "pl-tools";
    var search = document.createElement("input");
    search.type = "search";
    search.className = "form-control form-control-sm pl-search";
    search.placeholder = root.getAttribute("data-search-label") || "Search";
    search.setAttribute("aria-label", "Search this list");
    search.setAttribute("autocomplete", "off");
    tools.appendChild(search);
    anchor.parentNode.insertBefore(tools, anchor);

    var foot = document.createElement("div");
    foot.className = "pl-foot form-text";
    var count = document.createElement("span");
    count.className = "pl-count";
    count.setAttribute("aria-live", "polite");
    foot.appendChild(count);
    var clear = null;
    if (!root.hasAttribute("data-pl-no-clear") && (!single || noneBox)) {
      clear = document.createElement("button");
      clear.type = "button";
      clear.className = "btn btn-link btn-sm pl-clear";
      clear.textContent = "Clear";
      foot.appendChild(document.createTextNode(" "));
      foot.appendChild(clear);
    }
    anchor.parentNode.insertBefore(foot, anchor.nextSibling);

    function rowsOf(group) {
      return rows.filter(function (r) { return group.contains(r); });
    }
    function headTick(group) {
      var head = group.querySelector(":scope > [data-pl-head]");
      return head ? head.querySelector("[data-pl-tick]") : null;
    }
    function isShown(el) { return !el.hidden; }

    function values() {
      var out = [];
      root.querySelectorAll(NAMED).forEach(function (b) {
        if (isPick(b)) out.push(b.value);
      });
      return out;
    }

    function refresh() {
      var query = search.value.trim().toLowerCase();
      rows.forEach(function (r) {
        var text = (r.textContent || "").toLowerCase();
        r.hidden = query !== "" && text.indexOf(query) === -1;
      });
      // A group whose rows are all hidden is hidden, headings included. Deepest first.
      groups.slice().reverse().forEach(function (g) {
        var mine = rowsOf(g);
        var headText = ((g.querySelector(":scope > [data-pl-head] .pl-title") || {}).textContent || "").toLowerCase();
        var headHit = query !== "" && headText.indexOf(query) !== -1;
        if (headHit) mine.forEach(function (r) { r.hidden = false; });
        g.hidden = query !== "" && !mine.some(isShown);
      });
      groups.forEach(function (g) {
        var mine = rowsOf(g);
        var ticked = mine.filter(function (r) { return boxOf(r).checked; }).length;
        var n = g.querySelector(":scope > [data-pl-head] [data-pl-n]");
        if (n) n.textContent = ticked + " of " + mine.length;
        var tick = headTick(g);
        if (tick && mode === "all" && !tick.name) {
          var shown = mine.filter(isShown);
          var on = shown.filter(function (r) { return boxOf(r).checked; }).length;
          tick.checked = shown.length > 0 && on === shown.length;
          tick.indeterminate = on > 0 && on < shown.length;
        }
      });
      if (mode === "value") {
        // Rows below a ticked heading are greyed and say "via <heading>".
        root.querySelectorAll(".pl-covered").forEach(function (el) { el.classList.remove("pl-covered"); });
        groups.forEach(function (g) {
          var tick = headTick(g);
          if (!tick || !tick.checked) return;
          var label = (g.querySelector(":scope > [data-pl-head] .pl-title") || {}).textContent || "";
          g.querySelectorAll("[data-pl-row], [data-pl-group]").forEach(function (el) {
            el.classList.add("pl-covered");
            var note = el.querySelector(":scope > .pl-via, :scope > [data-pl-head] > .pl-via");
            if (!note) {
              note = document.createElement("span");
              note.className = "pl-via";
              var host = el.matches("[data-pl-group]") ? el.querySelector(":scope > [data-pl-head]") : el;
              var nEl = host.querySelector("[data-pl-n]");
              host.insertBefore(note, nEl);
            }
            note.textContent = "via " + label.trim();
          });
        });
        root.querySelectorAll(".pl-via").forEach(function (note) {
          var holder = note.closest("[data-pl-row], [data-pl-group]");
          if (holder && !holder.classList.contains("pl-covered")) note.remove();
        });
      }
      var total = rows.filter(function (r) { return isPick(boxOf(r)); }).length;
      var hiddenTicked = rows.filter(function (r) { return r.hidden && isPick(boxOf(r)); }).length;
      count.textContent = total + " " + (total === 1 ? nounOne : noun) + (hiddenTicked ? " · " + hiddenTicked + " hidden by the search" : "");
      if (clear) clear.disabled = values().length === 0 && total === 0;
    }

    function announce() {
      var vals = values();
      var named = root.querySelector(NAMED);
      root.dispatchEvent(new CustomEvent("picklist:change", {
        bubbles: true,
        detail: { root: root, name: named ? named.name : "", values: vals, count: rows.filter(function (r) { return isPick(boxOf(r)); }).length },
      }));
    }

    root.addEventListener("change", function (e) {
      var t = e.target;
      if (!t.matches || !t.matches(BOX)) return;
      if (t.hasAttribute("data-pl-tick") && !t.name) {
        // Group tick in "all" mode: every row the search leaves shown, then one event.
        var g = t.closest("[data-pl-group]");
        rowsOf(g).filter(isShown).forEach(function (r) { boxOf(r).checked = t.checked; });
        refresh();
        announce();
        return;
      }
      refresh();
      announce();
    });
    search.addEventListener("input", refresh);
    search.addEventListener("keydown", function (e) { if (e.key === "Enter") e.preventDefault(); });
    // Single mode: nothing picked is the "none" row.
    function noneIfEmpty() {
      if (noneBox && !values().length) noneBox.checked = true;
    }
    if (clear) {
      clear.addEventListener("click", function () {
        root.querySelectorAll(BOX).forEach(function (b) {
          if (b.hasAttribute("data-pl-tick") && !b.name) return;
          b.checked = false;
        });
        noneIfEmpty();
        refresh();
        announce();
      });
    }

    var api = {
      values: values,
      refresh: refresh,
      clear: function () {
        root.querySelectorAll(BOX).forEach(function (b) { b.checked = false; });
        noneIfEmpty();
        refresh();
        announce();
      },
      set: function (list) {
        var want = new Set((list || []).map(String));
        root.querySelectorAll(BOX).forEach(function (b) {
          if (b.hasAttribute("data-pl-tick") && !b.name) return;
          b.checked = want.has(b.value);
        });
        noneIfEmpty();
        refresh();
        announce();
      },
    };
    root.picklist = api;
    refresh();
    return api;
  }

  function init(scope) {
    var base = scope || document;
    if (base.matches && base.matches("[data-picklist]")) setup(base);
    base.querySelectorAll("[data-picklist]").forEach(setup);
  }

  window.RCJPickList = { init: init, initAll: function () { init(document); } };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { init(document); });
  } else {
    init(document);
  }
})();

// Popover mode (filter bars): [data-pl-popover] wraps a button and a panel holding a pick list.
// The button reads "Label: all | A, B | n selected". The panel opens under the button; closing it
// (click outside, Esc, Apply) submits the enclosing form when the selection changed; in a
// [data-auto-submit="live"] GET form a tick submits at once (debounced) and there is no Apply.
(function () {
  "use strict";

  function summary(pop, list) {
    var label = pop.getAttribute("data-label") || "";
    var names = [];
    list.querySelectorAll('[data-pl-row] input:checked:not([value=""])').forEach(function (b) {
      var row = b.closest("[data-pl-row]");
      var text = ((row.querySelector("label, .form-check-label") || row).textContent || "").trim();
      var m = /\(([^)]+)\)\s*$/.exec(text);
      names.push(m ? m[1] : text);
    });
    var what = names.length === 0 ? pop.getAttribute("data-empty") || "all" : names.length <= 2 ? names.join(", ") : names.length + " selected";
    return label + ": " + what;
  }

  function setupPop(pop) {
    if (pop.dataset.plPopReady) return;
    var btn = pop.querySelector("[data-pl-pop-btn]");
    var panel = pop.querySelector("[data-pl-pop-panel]");
    var list = pop.querySelector("[data-picklist]");
    var apply = pop.querySelector("[data-pl-apply]");
    if (!btn || !panel || !list) return;
    var openValues = null;

    function key() {
      return Array.prototype.map.call(list.querySelectorAll('input[name]:checked'), function (b) { return b.value; }).sort().join("\u0000");
    }
    function refreshLabel() { btn.textContent = summary(pop, list); }
    function open() {
      openValues = key();
      panel.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      var search = pop.querySelector(".pl-search");
      if (search) search.focus();
    }
    pop.plOpen = open; // tab_swap.js reopens a popover that was open when its form was swapped
    // A pick list in a [data-auto-submit="live"] GET form applies on tick (debounced) and has no Apply
    // link; the submit is caught by tab_swap.js, which updates the page in place.
    var gform = pop.closest('form[data-auto-submit="live"]');
    var auto = !!gform && (gform.getAttribute("method") || "get").toLowerCase() === "get";
    var timer = null;
    if (auto && apply) { (apply.closest(".pl-pop-foot") || apply).remove(); apply = null; }
    function submitForm() {
      var form = pop.closest("form");
      if (form && !pop.closest("[data-pl-no-submit]")) { form.requestSubmit(); }
    }
    pop.plClose = function (submit) {
      if (panel.hidden) return;
      panel.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      refreshLabel();
      if (submit && !auto && key() !== openValues) submitForm();
    };
    btn.addEventListener("click", function () { if (panel.hidden) open(); else pop.plClose(true); });
    if (apply) apply.addEventListener("click", function (e) { e.preventDefault(); pop.plClose(true); btn.focus(); });
    list.addEventListener("picklist:change", function () {
      refreshLabel();
      if (!auto) return;
      clearTimeout(timer);
      timer = setTimeout(submitForm, 300);
    });
    panel.hidden = true;
    btn.hidden = false;
    pop.dataset.plPopReady = "1";
    refreshLabel();
  }

  function initPops(scope) {
    (scope || document).querySelectorAll("[data-pl-popover]").forEach(setupPop);
  }
  // One outside-click and one Esc handler for every popover, so a swapped-in page adds none.
  document.addEventListener("click", function (e) {
    document.querySelectorAll("[data-pl-popover]").forEach(function (pop) {
      if (pop.plClose && !pop.contains(e.target)) pop.plClose(true);
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var pop = e.target.closest && e.target.closest("[data-pl-popover]");
    if (!pop || !pop.plClose) return;
    pop.plClose(true);
    var btn = pop.querySelector("[data-pl-pop-btn]");
    if (btn) btn.focus();
  });

  var prev = window.RCJPickList.init;
  window.RCJPickList.init = function (scope) { prev(scope); initPops(scope); };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { initPops(document); });
  } else {
    initPops(document);
  }
  // A page swapped in by tab_swap.js carries new lists.
  document.addEventListener("content:swapped", function () {
    window.RCJPickList.init(document);
  });
})();
