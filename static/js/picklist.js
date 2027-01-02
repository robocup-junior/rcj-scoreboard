// The pick list (core.web.widgets.PickList): the one chooser of the app.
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
// It adds: a search box (from 5 rows, the "none" row not counted, or always with data-search),
// "n of m" in each heading, the footer "n selected - Clear", and it never moves a row. Group tick, per container
// (data-group):
//   all    ticks every row of the group that the search leaves shown (heading tick = filter "all SE teams")
//   value  the heading checkbox is itself a value (it carries a name); rows below a ticked
//          heading are greyed "via <heading>" and keep whatever they stored
// Options: data-select-all (multi: a "Select all" tick above the list; it ticks or unticks the
// rows the search leaves shown, is not a value of the form and is there only with the script),
// data-pl-no-clear (hide Clear), data-noun ("selected" by default), data-noun-one (the
// same for one: "team selected"; default data-noun).
//
// Closed field: the widget wraps the list in [data-pl-popover] > [data-pl-pop-btn] +
// [data-pl-pop-panel]. Without this script the button stays hidden and the list is a plain
// radio/checkbox list. With it the list is closed into the button, which shows the pick (single:
// its label, or the "none" row's / data-empty when nothing is picked; multi: data-empty, one or
// two names, or "n selected"), prefixed "Label: " in a filter bar ([data-pl-filter]). Click,
// Enter, Space or ArrowDown opens the panel (focus to the search box, or to the picked row);
// Esc and a click outside close it. Single: picking a row closes it and focus goes back to the
// button; the arrow keys move the pick without closing. No Apply: in a
// [data-auto-submit], [data-saved-filter] or [data-filter-swap] form (a filter, an inline row) a
// pick or tick submits the form at once, through form.requestSubmit()
// (tab_swap.js updates a filter page in place and reopens the panel); a filter-bar list (popover=)
// in another GET form submits when its panel closes after a change; any other form, GET or POST,
// submits only with its own button; [data-pl-no-submit] (on the list or an ancestor, e.g. a form
// that submits on pick itself) never submits. A list that already sits in a drop-down of its own
// (details[data-drop], details.item-pick) stays open in it; any other <details> (a card) holds the
// closed field. refresh() also picks up
// rows a page added to the list.
//
// Events (bubbling from the container):
//   picklist:search  after the search input has filtered the rows
//   picklist:change  detail {root, name, values, count}   once after any tick, group tick, Clear, set()
//   The native "change" still fires for a tick the user makes on a row, but a group tick and
//   Clear set their rows silently and fire picklist:change once: listen to that on grouped lists.
//   (Clear on a single list picks its none row with a native "change", like any pick.)
// API: container.picklist = {values(), set(array), clear(), refresh(), query(), add(value, label,
// heading)}: query() is the search text; add() puts a new row (under the group called heading,
// made when missing; none: at the top), ticks it, clears the search and fires picklist:change.
// window.RCJPickList.init(root)
// sets up lists added later (init is idempotent), RCJPickList.initAll() scans the document.
(function () {
  "use strict";

  var BOX = 'input[type="checkbox"], input[type="radio"]';
  var NAMED = 'input[type="checkbox"][name], input[type="radio"][name]';
  var SEARCH_FROM = 5;
  var OWN_DROP = "details[data-drop], details.item-pick"; // calendar drop-downs, "Pick people", Locations
  var LIVE_FORM = "form[data-auto-submit], form[data-saved-filter], form[data-filter-swap]"; // as tab_swap.js's filters
  function boxOf(row) { return row.querySelector(BOX); }
  function isPick(b) { return b.checked && b.value !== ""; }
  function rowText(row) {
    return ((row.querySelector("label, .form-check-label") || row).textContent || "").trim();
  }

  function setup(root) {
    if (root.picklist) return root.picklist;
    var mode = root.getAttribute("data-group") || "all";
    var noun = root.getAttribute("data-noun") || pgettext("after a number", "selected");
    var nounOne = root.getAttribute("data-noun-one") || noun;
    var rows = Array.prototype.slice.call(root.querySelectorAll("[data-pl-row]")).filter(boxOf);
    var groups = Array.prototype.slice.call(root.querySelectorAll("[data-pl-group]"));
    // A list that always searches (data-search) is set up empty too: rows may be added to it.
    var alwaysSearch = root.hasAttribute("data-search");
    if (!rows.length && !alwaysSearch) return null;
    var noneBox = root.querySelector('[data-pl-row] input[type="radio"][value=""]');
    var single = !!root.querySelector('[data-pl-row] input[type="radio"]');

    // Tools go above the list (above the table-wrap when the rows are a table body); a closed
    // list in a table cell keeps them in its panel.
    var table = root.closest("[data-pl-popover]") ? null : root.closest("table");
    var anchor = table ? table.closest(".table-wrap") || table : root;
    var search = null;
    var all = null; // the "Select all" tick: a multi list with data-select-all
    var wantSearch = alwaysSearch || rows.filter(function (r) { return boxOf(r).value !== ""; }).length >= SEARCH_FROM;
    if (wantSearch || (root.hasAttribute("data-select-all") && !single)) {
      var tools = document.createElement("div");
      tools.className = "pl-tools";
      if (wantSearch) {
        search = document.createElement("input");
        search.type = "search";
        search.className = "form-control form-control-sm pl-search";
        search.placeholder = root.getAttribute("data-search-label")
          || pgettext("search field", "Search");
        search.setAttribute("aria-label", gettext("Search this list"));
        search.setAttribute("autocomplete", "off");
        tools.appendChild(search);
      }
      if (root.hasAttribute("data-select-all") && !single) {
        var wrap = document.createElement("label");
        wrap.className = "form-check pl-selectall";
        all = document.createElement("input");
        all.type = "checkbox";
        all.className = "form-check-input";
        var text = document.createElement("span");
        text.className = "form-check-label";
        text.textContent = gettext("Select all");
        wrap.appendChild(all);
        wrap.appendChild(text);
        tools.appendChild(wrap);
      }
      anchor.parentNode.insertBefore(tools, anchor);
    }

    var foot = document.createElement("div");
    foot.className = "pl-foot form-text";
    var count = document.createElement("span");
    count.className = "pl-count";
    count.setAttribute("aria-live", "polite");
    count.hidden = single; // a single pick shows in the field: no "0 selected" beside Clear
    foot.appendChild(count);
    var clear = null;
    if (!root.hasAttribute("data-pl-no-clear") && (!single || noneBox)) {
      clear = document.createElement("button");
      clear.type = "button";
      clear.className = "btn btn-link btn-sm pl-clear";
      clear.textContent = pgettext("empties a selection", "Clear");
      foot.appendChild(document.createTextNode(" "));
      foot.appendChild(clear);
    }
    // A single list without a "none" row has nothing to clear, and its field shows the pick.
    if (!single || clear) anchor.parentNode.insertBefore(foot, anchor.nextSibling);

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
      // Rows a page added since (a new template in Mail) are searched and counted too.
      rows = Array.prototype.slice.call(root.querySelectorAll("[data-pl-row]")).filter(boxOf);
      groups = Array.prototype.slice.call(root.querySelectorAll("[data-pl-group]"));
      // Runs of spaces count as one, on both sides ("Room  B" is found by "Room B").
      var query = search ? search.value.trim().replace(/\s+/g, " ").toLowerCase() : "";
      rows.forEach(function (r) {
        var text = (r.textContent || "").replace(/\s+/g, " ").toLowerCase();
        r.hidden = query !== "" && text.indexOf(query) === -1;
      });
      // A group whose rows are all hidden is hidden, headings included. Deepest first.
      groups.slice().reverse().forEach(function (g) {
        var mine = rowsOf(g);
        var headText = ((g.querySelector(":scope > [data-pl-head] .pl-title") || {}).textContent || "").replace(/\s+/g, " ").toLowerCase();
        var headHit = query !== "" && headText.indexOf(query) !== -1;
        if (headHit) mine.forEach(function (r) { r.hidden = false; });
        g.hidden = query !== "" && !mine.some(isShown);
      });
      groups.forEach(function (g) {
        var mine = rowsOf(g);
        var ticked = mine.filter(function (r) { return boxOf(r).checked; }).length;
        var n = g.querySelector(":scope > [data-pl-head] [data-pl-n]");
        if (n) {
          n.textContent = interpolate(
            gettext("%(ticked)s of %(total)s"), { ticked: ticked, total: mine.length }, true
          );
        }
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
            note.textContent = interpolate(
              gettext("via %(heading)s"), { heading: label.trim() }, true
            );
          });
        });
        root.querySelectorAll(".pl-via").forEach(function (note) {
          var holder = note.closest("[data-pl-row], [data-pl-group]");
          if (holder && !holder.classList.contains("pl-covered")) note.remove();
        });
      }
      var total = rows.filter(function (r) { return isPick(boxOf(r)); }).length;
      var hiddenTicked = rows.filter(function (r) { return r.hidden && isPick(boxOf(r)); }).length;
      var unseen = interpolate(
        ngettext("%(count)s hidden by the search", "%(count)s hidden by the search", hiddenTicked),
        { count: hiddenTicked },
        true
      );
      count.textContent = total + " " + (total === 1 ? nounOne : noun)
        + (hiddenTicked ? " · " + unseen : "");
      if (clear) clear.disabled = !root.querySelector('input:checked:not(:disabled):not([value=""])');
      if (all) {
        // Like a group tick in mode "all": the rows the search leaves shown.
        var shownRows = rows.filter(isShown);
        var shownOn = shownRows.filter(function (r) { return boxOf(r).checked; }).length;
        all.checked = shownRows.length > 0 && shownOn === shownRows.length;
        all.indeterminate = shownOn > 0 && shownOn < shownRows.length;
      }
      if (root.plShow) root.plShow(); // the closed field's text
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
    if (all) {
      all.addEventListener("change", function (e) {
        e.stopPropagation(); // not a value of the form
        rows.filter(isShown).forEach(function (r) { boxOf(r).checked = all.checked; });
        refresh();
        announce();
      });
    }
    if (search) {
      search.addEventListener("input", function () {
        refresh();
        root.dispatchEvent(new CustomEvent("picklist:search", { bubbles: true }));
      });
      search.addEventListener("keydown", function (e) {
        if (e.key === "Enter") e.preventDefault();
        if (e.key !== "ArrowDown") return;
        // Into the list: the shown pick, else the first shown row.
        var shown = rows.filter(function (r) { return isShown(r) && !boxOf(r).disabled; });
        var to = shown.filter(function (r) { return isPick(boxOf(r)); })[0] || shown[0];
        if (to) { e.preventDefault(); boxOf(to).focus(); }
      });
    }
    // Single mode: nothing picked is the "none" row.
    function noneIfEmpty() {
      if (noneBox && !values().length) noneBox.checked = true;
    }
    // A locked tick (e.g. a league already in use) must survive Clear.
    function clearSelection() {
      root.querySelectorAll(BOX).forEach(function (b) {
        if (b.disabled || (b.hasAttribute("data-pl-tick") && !b.name)) return;
        b.checked = false;
      });
      noneIfEmpty();
    }
    if (clear) {
      clear.addEventListener("click", function () {
        var had = values().length > 0;
        clearSelection();
        if (single && noneBox && had) {
          // Clearing a single list is picking its none row: a native "change" like any pick, for
          // scripts that listen to that (the handler above refreshes and announces).
          noneBox.dispatchEvent(new Event("change", { bubbles: true }));
          return;
        }
        refresh();
        announce();
      });
    }

    function groupCalled(heading) {
      var scroll = root.querySelector("[data-pl-scroll]") || root;
      if (!heading) return scroll;
      var found = groups.filter(function (g) {
        var title = g.querySelector(":scope > [data-pl-head] .pl-title");
        return title && title.textContent.trim() === heading;
      })[0];
      if (found) return found;
      // A new top-level group, as the widget draws one (multi, mode "all"), listed first.
      var group = document.createElement("div");
      group.className = "pl-group";
      group.setAttribute("data-pl-group", "");
      group.setAttribute("data-depth", "0");
      group.style.setProperty("--pl-depth", "0");
      var head = document.createElement("div");
      head.className = "pl-head";
      head.setAttribute("data-pl-head", "");
      var id = (root.id || "pl") + "_g" + groups.length + "_new";
      var title = document.createElement(single ? "span" : "label");
      title.className = "pl-title";
      title.textContent = heading;
      if (!single) {
        var tick = document.createElement("input");
        tick.type = "checkbox";
        tick.className = "form-check-input";
        tick.id = id;
        tick.setAttribute("data-pl-tick", "");
        tick.setAttribute(
          "aria-label", interpolate(gettext("Every row of %(heading)s"), { heading: heading }, true)
        );
        head.appendChild(tick);
        title.htmlFor = id;
      }
      head.appendChild(title);
      var n = document.createElement("span");
      n.className = "pl-n";
      n.setAttribute("data-pl-n", "");
      head.appendChild(n);
      group.appendChild(head);
      scroll.insertBefore(group, scroll.firstChild);
      return group;
    }

    function add(value, label, heading) {
      value = String(value);
      var box = Array.prototype.slice.call(root.querySelectorAll(NAMED)).filter(function (b) { return b.value === value; })[0];
      if (!box) {
        var holder = groupCalled(heading);
        var row = document.createElement("div");
        row.className = "form-check pl-row";
        row.setAttribute("data-pl-row", "");
        box = document.createElement("input");
        box.type = single ? "radio" : "checkbox";
        box.className = "form-check-input";
        box.name = root.getAttribute("data-name") || "";
        box.value = value;
        box.id = (root.id || "pl") + "_" + value;
        var text = document.createElement("label");
        text.className = "form-check-label";
        text.htmlFor = box.id;
        text.textContent = label;
        row.appendChild(box);
        row.appendChild(text);
        var head = holder.querySelector(":scope > [data-pl-head]");
        holder.insertBefore(row, head ? head.nextSibling : holder.firstChild);
      }
      box.checked = true;
      if (search) search.value = "";
      refresh();
      announce();
      return box;
    }

    var api = {
      values: values,
      refresh: refresh,
      add: add,
      query: function () { return search ? search.value.trim() : ""; },
      clear: function () {
        clearSelection();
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

  // -- The closed field ---------------------------------------------------------------------

  var opened = []; // closed fields whose panel is open: one outside-click / Esc handler for all
  var uid = 0;

  function summary(pop, list) {
    var picked = [];
    // Rows and, in group mode "value", ticked headings (they carry a name): document order.
    list.querySelectorAll('[data-pl-row] input:checked:not([value=""]), [data-pl-head] input[name]:checked').forEach(function (b) {
      picked.push(rowText(b.closest("[data-pl-row], [data-pl-head]")));
    });
    var what;
    if (list.querySelector('[data-pl-row] input[type="radio"]')) {
      var none = list.querySelector('[data-pl-row] input[type="radio"][value=""]:checked');
      what = picked[0] || (none && rowText(none.closest("[data-pl-row]"))) || pop.getAttribute("data-empty") || "";
    } else if (!picked.length) {
      what = pop.getAttribute("data-empty") || "";
    } else if (picked.length <= 2) {
      // A league names itself by its code: "Soccer Entry (SE)" -> "SE".
      what = picked.map(function (text) {
        var code = !pop.hasAttribute("data-no-codes") && /\(([A-Z][A-Za-z0-9]{0,4})\)$/.exec(text);
        return code ? code[1] : text;
      }).join(", ");
    } else {
      what = interpolate(
        ngettext("%(count)s selected", "%(count)s selected", picked.length),
        { count: picked.length },
        true
      );
    }
    return what;
  }

  function setupPop(pop) {
    if (pop.plClose) return;
    var btn = pop.querySelector("[data-pl-pop-btn]");
    var panel = pop.querySelector("[data-pl-pop-panel]");
    var list = pop.querySelector("[data-picklist]");
    if (!btn || !panel || !list) return;
    if (pop.parentElement && pop.parentElement.closest(OWN_DROP)) {
      // Already in a drop-down of its own (the calendar's Leagues): the list stays open there.
      // Any other <details> (a card, a collapsible add form) only holds the closed field.
      pop.removeAttribute("data-pl-popover");
      pop.classList.remove("pl-pop", "pl-field");
      btn.remove();
      return;
    }
    var filter = pop.hasAttribute("data-pl-filter");
    var single = !!list.querySelector('[data-pl-row] input[type="radio"]');
    var legend = pop.closest("fieldset") && pop.closest("fieldset").querySelector(":scope > legend");
    // The name: data-label, else the list's own .form-label just before it (a hand-rendered form),
    // else the fieldset legend (the legend names the group, so it is the last resort).
    var before = pop.previousElementSibling;
    if (before && !before.matches(".form-label")) before = null;
    var label = pop.getAttribute("data-label") || (before ? before.textContent.trim() : "")
      || (legend ? legend.textContent.trim() : "");
    var form = pop.closest("form");
    // Submits on a pick: a filter or auto-submit form, or a filter-bar list (popover=) in any GET
    // form (as it did on close before). Another GET form, such as "Add an interview", waits for its button.
    var live = !!form && form.matches(LIVE_FORM);
    var auto = !!form && !pop.closest("[data-pl-no-submit]")
      && (live || (filter && (form.getAttribute("method") || "get").toLowerCase() === "get"));
    var keyMove = false;

    function key() {
      return Array.prototype.map.call(list.querySelectorAll("input[name]:checked"), function (b) { return b.value; }).sort().join("\u0000");
    }
    var sent = key(); // what the page shows now

    btn.id = btn.id || "pl-btn-" + ++uid;
    panel.id = panel.id || btn.id + "-panel";
    btn.setAttribute("aria-controls", panel.id);
    panel.setAttribute("role", "dialog");
    // A manual popover (top layer): no ancestor's overflow or stacking context clips or covers it.
    var floating = typeof panel.showPopover === "function";
    if (floating) panel.setAttribute("popover", "manual");
    if (label) panel.setAttribute("aria-label", label);

    function show() {
      var what = summary(pop, list);
      btn.textContent = filter ? label + ": " + what : what;
      if (!filter && label) btn.setAttribute("aria-label", label + ": " + what);
    }
    list.plShow = show;

    function submitIfChanged() {
      if (!auto || key() === sent) return;
      sent = key();
      form.requestSubmit();
    }

    // Under the field, left edges aligned; flipped above it when there is no room below and more
    // above; kept inside the window. Run on open, scroll and resize.
    pop.plPlace = function () {
      if (!floating || panel.hidden) return;
      var field = btn.getBoundingClientRect();
      var width = document.documentElement.clientWidth, height = window.innerHeight;
      panel.style.minWidth = field.width + "px";
      var w = panel.offsetWidth, h = panel.offsetHeight;
      var left = field.left + w > width - 8 ? field.right - w : field.left;
      var below = height - field.bottom - 10, above = field.top - 10;
      var top = h > below && above > below ? field.top - 2 - h : field.bottom + 2;
      panel.style.left = Math.max(8, left) + "px";
      panel.style.top = Math.max(4, top) + "px";
    };

    function open() {
      if (!panel.hidden) return;
      opened.slice().forEach(function (other) { other.plClose(false); });
      panel.hidden = false;
      if (floating) {
        panel.showPopover();
        pop.plPlace();
      }
      btn.setAttribute("aria-expanded", "true");
      opened.push(pop);
      var picked = list.querySelector('[data-pl-row]:not([hidden]) input:checked');
      var scroll = list.querySelector("[data-pl-scroll]");
      if (picked && scroll) scroll.scrollTop = picked.closest("[data-pl-row]").offsetTop - scroll.clientHeight / 2;
      var to = panel.querySelector(".pl-search") || picked || list.querySelector("[data-pl-row]:not([hidden]) input");
      if (to) to.focus();
    }
    pop.plOpen = open; // tab_swap.js reopens a panel that was open when its form was swapped
    pop.plClose = function (back) {
      if (opened.indexOf(pop) !== -1) opened.splice(opened.indexOf(pop), 1);
      if (panel.hidden || !pop.isConnected) return; // a swapped-out page's panel
      panel.hidden = true;
      if (floating && panel.matches(":popover-open")) panel.hidePopover();
      btn.setAttribute("aria-expanded", "false");
      show();
      if (back) btn.focus();
      submitIfChanged();
    };

    btn.addEventListener("click", function () { if (panel.hidden) open(); else pop.plClose(true); });
    pop.addEventListener("keydown", function (e) {
      keyMove = /^Arrow/.test(e.key);
      if (e.target === btn) {
        if (e.key === "ArrowDown") { e.preventDefault(); open(); }
      } else if (e.key === "Enter" && e.target.matches(BOX)) {
        e.preventDefault(); // not the form's implicit submit
        if (single && !e.target.checked) e.target.click(); // picks it, and the click closes
        else pop.plClose(true);
      }
      if (e.key === "Escape" && !panel.hidden) {
        e.preventDefault();
        e.stopPropagation(); // a pick list in a dialog closes, not the dialog
        pop.plClose(true);
      }
    });
    pop.addEventListener("keyup", function () { keyMove = false; });
    // Single: a click (or Space) on a row picks it and closes; the arrow keys only move the pick.
    list.addEventListener("click", function (e) {
      if (!single || keyMove || !e.target.matches('input[type="radio"]')) return;
      setTimeout(function () { pop.plClose(true); }, 0); // after the native change
    });
    list.addEventListener("picklist:change", function () {
      // Every tick submits at once: tab_swap.js lets the newest request win, and a tick
      // held back for a debounce would be lost on a form swapped out meanwhile.
      if (!single && live && auto) submitIfChanged();
    });
    panel.hidden = true;
    btn.hidden = false;
    pop.setAttribute("data-pl-pop-ready", "");
    show();
  }

  function init(scope) {
    var base = scope || document;
    if (base.matches && base.matches("[data-picklist]")) setup(base);
    base.querySelectorAll("[data-picklist]").forEach(setup);
    base.querySelectorAll("[data-pl-popover]").forEach(setupPop);
  }

  function place() { opened.forEach(function (pop) { pop.plPlace(); }); }
  window.addEventListener("resize", place);
  document.addEventListener("scroll", function (e) {
    if (opened.length && !(e.target.closest && e.target.closest("[data-pl-pop-panel]"))) place();
  }, true);

  document.addEventListener("click", function (e) {
    opened.slice().forEach(function (pop) {
      if (!pop.contains(e.target)) pop.plClose(false);
    });
  });
  document.addEventListener("focusin", function (e) {
    // Tabbing out of an open panel closes it, as a click outside does. Pressing on a row's name
    // focuses the dialog around the panel, which is no way out.
    opened.slice().forEach(function (pop) {
      if (!pop.contains(e.target) && !e.target.contains(pop)) pop.plClose(false);
    });
  });

  window.RCJPickList = { init: init, initAll: function () { init(document); } };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { init(document); });
  } else {
    init(document);
  }
  // A page swapped in by tab_swap.js carries new lists.
  document.addEventListener("content:swapped", function () { init(document); });
})();
