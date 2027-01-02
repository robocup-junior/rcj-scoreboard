// Shared page-level progressive-enhancement behaviors (loaded deferred on every page via
// templates/base.html). Each behavior is self-guarding and delegated where DOM swaps occur.
(function () {
  "use strict";

  var doc = document;

  // ---- Focus "Not saved" error summary on load --------------------------------------------
  var summary = doc.querySelector("[data-error-summary]");
  if (summary) summary.focus();

  // ---- Scroll restoration across server-form submits --------------------------------------
  // One position, for the page the submit opens. The next page shown takes it out, whichever
  // it is, and scrolls to it only when it is the page the position was saved for: a save that
  // redirects elsewhere opens that page at its top, where its message is.
  (function () {
    var KEY = "rcj-scroll";
    function path(url) { return new URL(url || location.href, location.href).pathname; }
    function save(url) { try { sessionStorage.setItem(KEY, JSON.stringify([path(url), scrollX, scrollY])); } catch (e) {} }
    // What the server said is at the top of the page: it moves to a toast when that is out of view.
    function sayAgain() {
      doc.querySelectorAll(".messages-wrap > .alert").forEach(function (alert) {
        var box = alert.getBoundingClientRect();
        var seen = doc.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        if (seen && alert.contains(seen)) return;
        var level = (alert.className.match(/alert-(success|warning)/) || [])[1] || "info";
        window.rcj.toast(alert.textContent.trim(), { level: level });
        alert.remove(); // said once
      });
    }
    window.RCJScrollKeep = { save: save };
    doc.addEventListener("submit", function (e) { if (!e.defaultPrevented) save(); });
    window.addEventListener("pageshow", function () {
      try {
        var value = sessionStorage.getItem(KEY);
        if (!value) return;
        sessionStorage.removeItem(KEY);
        var saved = JSON.parse(value);
        if (saved[0] !== path() || doc.querySelector("[data-error-summary], .messages-wrap > .alert-danger")) return;
        requestAnimationFrame(function () {
          scrollTo({ left: saved[1], top: saved[2], behavior: "instant" });
          sayAgain();
        });
      } catch (e) {}
    });
  })();

  // ---- <details data-popover> close on Escape / outside click or focus --------------------
  (function () {
    var SELECTOR = "details[data-popover][open]";
    doc.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      var open = doc.querySelector(SELECTOR + ":focus-within") || doc.querySelector(SELECTOR);
      if (!open) return;
      open.open = false;
      var s = open.querySelector("summary");
      if (s) s.focus();
    });
    function closeOutside(e) {
      doc.querySelectorAll(SELECTOR).forEach(function (d) {
        if (!d.contains(e.target)) d.open = false;
      });
    }
    doc.addEventListener("click", closeOutside);
    doc.addEventListener("focusin", closeOutside);
  })();

  // ---- Whole-row navigation for <tr data-href> --------------------------------------------
  (function () {
    var INTERACTIVE = "a, button, input, select, textarea, label, [role='button']";
    function follow(e, newTab) {
      if (e.target.closest(INTERACTIVE)) return;
      var row = e.target.closest("tr[data-href]");
      var href = row && row.getAttribute("data-href");
      if (!href) return;
      e.preventDefault();
      if (newTab) window.open(href, "_blank", "noopener");
      else window.location.assign(href);
    }
    doc.addEventListener("click", function (e) {
      if (!e.defaultPrevented && e.button === 0) follow(e, e.metaKey || e.ctrlKey || e.shiftKey);
    });
    doc.addEventListener("auxclick", function (e) {
      if (e.button === 1) follow(e, true);
    });
  })();

  // ---- Disable [data-submit-once] button on next tick after submit ------------------------
  doc.addEventListener("submit", function (e) {
    // Not sent yet: a confirmation is open. A disabled button would leave its value out later.
    if (e.defaultPrevented) return;
    var button = e.submitter;
    if (!button || !button.hasAttribute("data-submit-once")) return;
    window.setTimeout(function () { button.disabled = true; }, 0);
  });

  // ---- Modalize #publish-reminder cancel dialog if present --------------------------------
  (function () {
    var dialog = doc.getElementById("publish-reminder");
    if (!dialog || typeof dialog.showModal !== "function") return;
    dialog.close();
    dialog.showModal();
    var first = dialog.querySelector("[data-publish-reminder-go], [data-publish-reminder-later]");
    if (first) first.focus();
  })();

  // ---- Delegated [data-open-dialog="<id>"] and dialog [data-close-dialog] -----------------
  doc.addEventListener("click", function (e) {
    var open = e.target.closest && e.target.closest("[data-open-dialog]");
    if (open) {
      e.preventDefault();
      var dialog = doc.getElementById(open.dataset.openDialog);
      // A step inside a dialog (Next, an entry of More) takes its place instead of covering it.
      if (open.hasAttribute("data-replaces-dialog")) open.closest("dialog").close();
      if (dialog && dialog.showModal) dialog.showModal();
      return;
    }
    var close = e.target.closest && e.target.closest("dialog [data-close-dialog]");
    if (close) close.closest("dialog").close();
  });

  // ---- [data-reveal-when="<name>" data-reveal-value="<val>"] ------------------------------
  (function () {
    function chosen(name) {
      var box = doc.querySelector('input[name="' + name + '"]:checked');
      return box ? box.value : "";
    }
    function sync() {
      doc.querySelectorAll("[data-reveal-when]").forEach(function (box) {
        var name = box.dataset.revealWhen;
        box.hidden = chosen(name) !== box.dataset.revealValue;
        if (!box.id) return;
        doc.querySelectorAll('input[name="' + name + '"]').forEach(function (input) {
          if (input.value === box.dataset.revealValue) input.setAttribute("aria-controls", box.id);
        });
      });
    }
    doc.addEventListener("change", function (e) {
      if (e.target.matches && e.target.matches("input")) sync();
    });
    doc.addEventListener("content:swapped", sync);
    sync();
  })();

  // ---- [data-enables="<selector>"] checkbox toggles disabled state of target --------------
  (function () {
    function syncBox(box) {
      var target = doc.querySelector(box.getAttribute("data-enables"));
      if (target) target.disabled = !box.checked;
    }
    function syncAll() { doc.querySelectorAll("input[data-enables]").forEach(syncBox); }
    doc.addEventListener("change", function (e) {
      if (e.target.matches && e.target.matches("input[data-enables]")) syncBox(e.target);
    });
    syncAll();
  })();

  // ---- Seed empty date/datetime pickers on tournament start day ---------------------------
  (function () {
    var marker = doc.querySelector("[data-tournament-start]");
    var day = marker && /^\d{4}-\d{2}-\d{2}$/.test(marker.getAttribute("data-tournament-start"))
      ? marker.getAttribute("data-tournament-start") : "";
    if (!day) return;

    function seedable(el) {
      return el && el.tagName === "INPUT" && !el.disabled && !el.readOnly
        && (el.type === "datetime-local" || el.type === "date")
        && !el.hasAttribute("data-no-seed") && !el.value;
    }
    function clear(el) {
      if (el.getAttribute("data-seeded") === "1") {
        el.removeAttribute("data-seeded");
        el.value = "";
      }
    }
    doc.addEventListener("focusin", function (e) {
      var el = e.target;
      if (!seedable(el)) return;
      el.value = el.type === "date" ? day : day + "T09:00";
      el.setAttribute("data-seeded", "1");
    });
    doc.addEventListener("focusout", function (e) {
      if (e.target.tagName === "INPUT") clear(e.target);
    });
    ["input", "change"].forEach(function (name) {
      doc.addEventListener(name, function (e) {
        if (e.target.tagName === "INPUT") e.target.removeAttribute("data-seeded");
      }, true);
    });
    doc.addEventListener("submit", function (e) {
      e.target.querySelectorAll("input[data-seeded]").forEach(clear);
    }, true);
  })();

  // ---- Shared confirmation dialog for form[data-confirm] / [data-confirm-button] ----------
  (function () {
    var approved = new WeakSet();
    window.rcjConfirm = function (message, onYes, yesLabel, options) {
      window.rcj.dialog.confirm(Object.assign({ body: message, action: yesLabel }, options)).then(function (ok) {
        if (ok) onYes();
      });
    };
    doc.addEventListener("submit", function (e) {
      var form = e.target;
      if (approved.has(form)) { approved.delete(form); return; }
      if (!window.rcj || !window.rcj.dialog) return;
      var button = e.submitter;
      var source = null;
      var message = null;
      if (button && button.hasAttribute("data-confirm-button")) {
        source = button;
        message = button.getAttribute("data-confirm-button");
      } else {
        var marked = form.closest && form.closest("form[data-confirm]");
        if (marked) { source = marked; message = marked.getAttribute("data-confirm"); }
      }
      if (message === null) return;
      var yesLabel = source.getAttribute("data-confirm-label") || source.getAttribute("data-confirm-action");
      e.preventDefault();
      window.rcj.dialog
        .confirm({
          body: message,
          action: yesLabel,
          danger: source.hasAttribute("data-confirm-danger"),
          anchor: button || form,
        })
        .then(function (ok) {
          if (!ok) return;
          approved.add(form);
          if (form.requestSubmit) form.requestSubmit(button || undefined);
          else form.submit();
        });
    }, true);
  })();

  // ---- Auto-submit filter forms (form[data-auto-submit]) ----------------------------------
  (function () {
    function typed(box) {
      return box.tagName === "INPUT" && (box.type === "search" || box.type === "text");
    }
    function setup(form) {
      if (form.dataset.autoSubmitReady) return;
      form.dataset.autoSubmitReady = "1";
      var live = form.getAttribute("data-auto-submit") === "live";
      var timer = null;
      function submit() { clearTimeout(timer); form.requestSubmit(); }
      var CHANGED = 'select, input[type="checkbox"], input[type="radio"]'
        + (live ? ', input[type="date"]' : "") + ", [data-submit-on-change]";
      form.addEventListener("change", function (e) {
        if (e.target.closest("[data-pl-popover]")) return;
        if (e.target.matches(CHANGED)) submit();
      });
      form.querySelectorAll("[data-auto-submit-fallback]").forEach(function (b) { b.hidden = true; });
      if (!live) return;
      form.addEventListener("input", function (e) {
        if (!typed(e.target) || e.target.closest("[data-pl-popover]")) return;
        clearTimeout(timer);
        timer = setTimeout(submit, 300);
      });
      form.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && typed(e.target) && !e.target.closest("[data-pl-popover]")) {
          e.preventDefault();
          submit();
        }
      });
    }
    function init() { doc.querySelectorAll("form[data-auto-submit]").forEach(setup); }
    init();
    doc.addEventListener("content:swapped", init);
  })();

  // ---- Non-auto-submit saved filter bars (form[data-saved-filter]) ------------------------
  (function () {
    var form = doc.querySelector("form[data-saved-filter]:not([data-auto-submit])");
    if (!form) return;
    var button = form.querySelector("[data-filter-submit]");
    if (button) button.hidden = true;
    var submitting = false;
    function submit(field) {
      if (submitting) return;
      submitting = true;
      var focus = form.querySelector('input[name="focus"]');
      if (!focus) {
        focus = doc.createElement("input");
        focus.type = "hidden";
        focus.name = "focus";
        form.appendChild(focus);
      }
      focus.value = field.name;
      form.submit();
    }
    function isSearch(field) { return field.tagName === "INPUT" && field.type === "search"; }
    form.addEventListener("change", function (e) {
      var field = e.target;
      if (field.closest("[data-pl-popover]")) return;
      var picks = field.tagName === "INPUT" && (field.type === "checkbox" || field.type === "date");
      if (field.tagName === "SELECT" || isSearch(field) || picks) submit(field);
    });
    form.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && isSearch(e.target) && !e.target.closest("[data-pl-popover]")) {
        e.preventDefault();
        submit(e.target);
      }
    });
    var focused = form.querySelector("[autofocus]");
    if (focused && typeof focused.setSelectionRange === "function" && focused.value) {
      var end = focused.value.length;
      focused.setSelectionRange(end, end);
    }
  })();

  // ---- Volunteer role-mark hover/focus/tap bubble ([data-role-mark]) ----------------------
  (function () {
    var MARK = "[data-role-mark]";
    var bubble = null;
    var shown = null;
    function hide() { if (bubble) bubble.remove(); bubble = shown = null; }
    function place() {
      if (!shown) return;
      if (!shown.isConnected) return hide();
      var at = shown.getBoundingClientRect();
      var left = Math.min(at.left, window.innerWidth - bubble.offsetWidth - 8);
      var below = at.bottom + 6;
      var fits = below + bubble.offsetHeight <= window.innerHeight;
      bubble.style.left = Math.max(8, left) + "px";
      bubble.style.top = (fits ? below : at.top - bubble.offsetHeight - 6) + "px";
    }
    function show(mark) {
      hide();
      shown = mark;
      bubble = doc.createElement("div");
      bubble.className = "role-mark-bubble";
      bubble.setAttribute("aria-hidden", "true");
      bubble.textContent = mark.dataset.roleMark;
      (doc.fullscreenElement || mark.closest("dialog[open]") || doc.body).append(bubble);
      place();
    }
    function follow(e) {
      var mark = e.target.closest && e.target.closest(MARK);
      if (mark) show(mark);
      else hide();
    }
    ["mouseover", "focusin", "click"].forEach(function (t) { doc.addEventListener(t, follow); });
    doc.addEventListener("focusout", hide);
    doc.addEventListener("scroll", place, true);
    doc.addEventListener("keydown", function (e) { if (e.key === "Escape") hide(); });
  })();

  // ---- Overflow scroll-hint arrows --------------------------------------------------------
  (function () {
    var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
    function behavior() { return reduce.matches ? "auto" : "smooth"; }
    var SELECTOR = ".table-wrap, .progress-table-wrap, .mre-rows";
    var DIRS = ["top", "bottom", "left", "right"];
    var GLYPHS = { top: "↑", bottom: "↓", left: "←", right: "→" };

    function update(el) {
      var tol = 2;
      el.classList.toggle("has-more-top", el.scrollTop > tol);
      el.classList.toggle("has-more-bottom", el.scrollTop + el.clientHeight < el.scrollHeight - tol);
      el.classList.toggle("has-more-left", el.scrollLeft > tol);
      el.classList.toggle("has-more-right", el.scrollLeft + el.clientWidth < el.scrollWidth - tol);
    }
    function arrow(dir, el) {
      var span = doc.createElement("span");
      span.className = "scroll-hint scroll-hint-" + dir;
      span.setAttribute("aria-hidden", "true");
      span.textContent = GLYPHS[dir];
      span.addEventListener("click", function () {
        var h = el.clientHeight * 0.9, w = el.clientWidth * 0.9;
        var by = { top: [0, -h], bottom: [0, h], left: [-w, 0], right: [w, 0] }[dir];
        if (el.scrollBy) el.scrollBy({ left: by[0], top: by[1], behavior: behavior() });
      });
      return span;
    }
    function setup(el) {
      if (el.dataset.scrollHints || !el.parentNode) return;
      el.dataset.scrollHints = "1";
      var frame = doc.createElement("div");
      frame.className = "scroll-frame";
      el.parentNode.insertBefore(frame, el);
      frame.appendChild(el);
      DIRS.forEach(function (d) { frame.appendChild(arrow(d, el)); });
      var run = function () { update(el); };
      el.addEventListener("scroll", run, { passive: true });
      if (window.ResizeObserver) {
        var ro = new ResizeObserver(run);
        ro.observe(el);
        if (el.firstElementChild) ro.observe(el.firstElementChild);
      }
      window.addEventListener("resize", run);
      run();
    }
    function setupPage() {
      var bar = doc.querySelector(".page-actions");
      if (!bar || !("IntersectionObserver" in window)) return;
      var sentinel = doc.createElement("div");
      sentinel.className = "scroll-sentinel";
      sentinel.setAttribute("aria-hidden", "true");
      bar.parentNode.insertBefore(sentinel, bar);
      var arrowEl = doc.createElement("span");
      arrowEl.className = "scroll-hint scroll-hint-page";
      arrowEl.setAttribute("aria-hidden", "true");
      arrowEl.textContent = "↓";
      arrowEl.addEventListener("click", function () {
        window.scrollBy({ top: window.innerHeight * 0.8, behavior: behavior() });
      });
      bar.insertBefore(arrowEl, bar.firstChild);
      new IntersectionObserver(function (entries) {
        bar.classList.toggle("has-more-bottom", !entries[entries.length - 1].isIntersecting);
      }).observe(sentinel);
    }
    function init() { doc.querySelectorAll(SELECTOR).forEach(setup); setupPage(); }
    if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
    else init();
  })();

  // ---- Table row selection & [data-bulk-bar] ----------------------------------------------
  (function () {
    function rowsOf(header) {
      var table = header.closest("table");
      if (!table) return [];
      var name = header.getAttribute("data-select-rows");
      return Array.prototype.filter.call(
        table.querySelectorAll('tbody input[type="checkbox"][name="' + name + '"]'),
        function (box) { return !box.disabled && !box.closest("[hidden]"); }
      );
    }
    function refresh(header) {
      var boxes = rowsOf(header);
      var ticked = boxes.filter(function (b) { return b.checked; }).length;
      header.checked = boxes.length > 0 && ticked === boxes.length;
      header.indeterminate = ticked > 0 && ticked < boxes.length;
      header.disabled = boxes.length === 0;
    }
    function updateBars() {
      doc.querySelectorAll("[data-bulk-bar]").forEach(function (bar) {
        var name = bar.getAttribute("data-bulk-bar");
        var n = doc.querySelectorAll('input[type="checkbox"][name="' + name + '"]:checked').length;
        bar.hidden = n === 0;
        bar.querySelectorAll("[data-bulk-count]").forEach(function (el) { el.textContent = n + " selected"; }); // not translated
        doc.querySelectorAll('[data-bulk-hint="' + name + '"]').forEach(function (el) { el.hidden = n > 0; });
        bar.dispatchEvent(new CustomEvent("bulk:change", { bubbles: true, detail: { count: n } }));
      });
    }
    function refreshAll() {
      doc.querySelectorAll("input[data-select-rows]").forEach(refresh);
      updateBars();
    }
    doc.addEventListener("change", function (e) {
      var box = e.target;
      if (!box.matches || !box.matches('input[type="checkbox"]')) return;
      if (box.hasAttribute("data-select-rows")) {
        rowsOf(box).forEach(function (row) { row.checked = box.checked; });
        box.indeterminate = false;
        updateBars();
        return;
      }
      var table = box.closest("table");
      var header = table && table.querySelector('input[data-select-rows="' + box.name + '"]');
      if (header) refresh(header);
      updateBars();
    });
    doc.addEventListener("click", function (e) {
      var clear = e.target.closest && e.target.closest("[data-bulk-clear]");
      var bar = clear && clear.closest("[data-bulk-bar]");
      if (!bar) return;
      var name = bar.getAttribute("data-bulk-bar");
      doc.querySelectorAll('input[type="checkbox"][name="' + name + '"]:checked').forEach(function (b) {
        b.checked = false;
      });
      refreshAll();
      var header = doc.querySelector('input[data-select-rows="' + name + '"]');
      if (header) header.focus();
    });
    doc.addEventListener("content:swapped", refreshAll);
    if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", refreshAll);
    else refreshAll();
  })();

  // ---- Copy link/text buttons ([data-copy-target], [data-copy-text]) ----------------------
  (function () {
    var clipboard = window.isSecureContext && navigator.clipboard;
    var feedback = new WeakMap();
    function showFeedback(button, message) {
      var previous = feedback.get(button);
      var label = previous ? previous.label : button.textContent;
      if (previous) clearTimeout(previous.timer);
      button.textContent = message;
      var timer = setTimeout(function () {
        button.textContent = label;
        feedback.delete(button);
      }, 2000);
      feedback.set(button, { label: label, timer: timer });
    }
    if (clipboard) {
      doc.querySelectorAll("[data-copy-target]").forEach(function (button) {
        if (doc.getElementById(button.dataset.copyTarget)) button.hidden = false;
      });
    }
    doc.addEventListener("click", function (e) {
      var button = e.target.closest && e.target.closest("[data-copy-target], [data-copy-text]");
      if (!button) return;
      if (!clipboard) { showFeedback(button, gettext("Copy unavailable")); return; }
      var target = button.dataset.copyTarget;
      var field = target ? doc.getElementById(target) : null;
      var value = field ? field.value : button.dataset.copyText;
      if (value === undefined) return;
      clipboard.writeText(value).then(
        function () { showFeedback(button, gettext("Copied")); },
        function () {
          if (field) { field.focus(); field.select(); }
          showFeedback(button, gettext("Couldn't copy"));
        }
      );
    });
  })();

  // ---- Collapsible card state persistence (details[data-remember-key]) --------------------
  (function () {
    var SELECTOR = "details[data-remember-key]";
    function key(card) { return window.rcj.local.key("card", card.dataset.rememberKey); }
    function apply(root) {
      (root || doc).querySelectorAll(SELECTOR).forEach(function (card) {
        var saved = window.rcj.local.get(key(card));
        if (saved === "open") card.open = true;
        else if (saved === "closed") card.open = false;
      });
    }
    doc.addEventListener("click", function (e) {
      var summaryEl = e.target.closest && e.target.closest("summary");
      var card = summaryEl && summaryEl.parentElement;
      if (!card || !card.matches(SELECTOR)) return;
      setTimeout(function () { window.rcj.local.set(key(card), card.open ? "open" : "closed"); }, 0);
    });
  document.addEventListener("content:swapped", function (e) { apply(e.detail && e.detail.root); });
    apply(doc);
  })();

  // ---- Inspection comparison toggle ([data-compare-toggle]) -------------------------------
  doc.querySelectorAll("[data-compare-toggle]").forEach(function (button) {
    button.addEventListener("click", function (e) {
      e.preventDefault();
      var open = button.getAttribute("aria-expanded") !== "true";
      button.setAttribute("aria-expanded", String(open));
      var panel = button.closest("[data-inspection-comparison]");
      panel.querySelectorAll("[data-comparison-cell]").forEach(function (cell) { cell.hidden = !open; });
      button.textContent = open ? "Hide the comparison" : button.dataset.compareLabel; // not translated
      panel.querySelector("[data-compare-state]").textContent = open
        ? "The record columns did not change." : "Showing the record as recorded."; // not translated
    });
  });

  // ---- Dashboard overdue review toast (#todo-dashboard [data-review-due]) -----------------
  doc.addEventListener("DOMContentLoaded", function () {
    var links = Array.prototype.slice.call(doc.querySelectorAll("#todo-dashboard [data-review-due]"));
    if (!links.length) return;
    var due = function (l) { return Number(l.dataset.reviewDue || Infinity); };
    var first = links.sort(function (a, b) { return due(a) - due(b); })[0];
    var message = links.length === 1 ? "Before kickoff" : links.length + " reviews before kickoff"; // not translated
    var toast = window.rcj.toast(message, { level: "warning", timeout: 10000 });
    var action = doc.createElement("a");
    action.href = first.href;
    action.textContent = first.textContent;
    toast.append(" · ", action);
  });

  // ---- Room added from calendar item popup (#loc-added) -----------------------------------
  (function () {
    var node = doc.getElementById("loc-added");
    if (!node || !window.opener || window.opener.closed) return;
    var added = JSON.parse(node.textContent);
    window.addEventListener("message", function (e) {
      var d = e.data || {};
      if (e.origin === location.origin && e.source === window.opener
        && d.type === "rcj:location-taken" && d.id === added.id) window.close();
    });
    window.opener.postMessage(added, location.origin);
  })();

  // ---- Checklist delete replacement box ([data-delete-dialog]) ----------------------------
  doc.querySelectorAll("[data-delete-dialog]").forEach(function (box) {
    var lines = box.querySelector("[data-disable-lines]");
    function sync() {
      var picked = box.querySelector('input[name="replacement"]:checked');
      lines.hidden = !!picked && picked.value !== "none";
    }
    box.addEventListener("change", sync);
    sync();
    window.addEventListener("pageshow", function () {
      requestAnimationFrame(function () {
        requestAnimationFrame(function () {
          box.scrollIntoView({ block: "nearest" });
          var field = box.querySelector("[data-pl-pop-btn]:not([hidden])")
            || box.querySelector('input[name="replacement"]:checked');
          if (field) field.focus({ preventScroll: true });
        });
      });
    });
  });

  // ---- Dashboard to-do filter ("No league" <-> "Show tournament-wide") --------------------
  doc.addEventListener("change", function (e) {
    var box = e.target;
    var form = box.form;
    if (!form) return;
    if (box.matches('input[name="league"][value="none"]') && box.checked) {
      var wide = form.querySelector('input[name="wide"][type="checkbox"]');
      if (wide) wide.checked = true;
    } else if (box.matches('input[name="wide"][type="checkbox"]') && !box.checked) {
      var none = form.querySelector('input[name="league"][value="none"]');
      if (!none || !none.checked) return;
      none.checked = false;
      var list = none.closest("[data-picklist]");
      if (list && list.picklist) list.picklist.refresh();
    }
  }, true);

  // ---- League form sport-specific config panels ([data-league-type-*-config]) -------------
  (function () {
    if (!doc.querySelector("input[name='league_type']")) return;
    var value = function () { return (doc.querySelector("input[name='league_type']:checked") || {}).value || ""; };
    var panels = ["soccer", "rescue", "onstage"].reduce(function (acc, type) {
      doc.querySelectorAll("[data-league-type-" + type + "-config]").forEach(function (el) {
        acc.push({ type: type, el: el });
      });
      return acc;
    }, []);
    function sync() {
      var current = value();
      panels.forEach(function (p) {
        var active = current === p.type;
        p.el.hidden = !active;
        p.el.querySelectorAll("input, select, textarea").forEach(function (i) { i.disabled = !active; });
      });
    }
    doc.addEventListener("change", function (e) { if (e.target && e.target.name === "league_type") sync(); });
    sync();
  })();

  // ---- Enquiry assignee picklist scoping (#assignee-scopes) -------------------------------
  doc.addEventListener("DOMContentLoaded", function () {
    var data = doc.getElementById("assignee-scopes");
    if (!data) return;
    var scopes = JSON.parse(data.textContent);
    var form = data.closest("form");
    var list = form.querySelector("#id_assignee");
    var scroll = list.querySelector("[data-pl-scroll]");
    var rows = Array.prototype.slice.call(scroll.querySelectorAll("[data-pl-row]"));
    function refresh(initial) {
      var sport = form.elements.category.value === "league" ? form.elements.sport.value : "";
      var choices = rows.filter(function (row) {
        var input = row.querySelector("input");
        if (initial && input.checked) return true;
        if (!input.value || scopes[input.value].indexOf(sport) >= 0) return true;
        input.checked = false;
        return false;
      });
      scroll.replaceChildren.apply(scroll, choices);
      if (!scroll.querySelector("input:checked")) scroll.querySelector('input[value=""]').checked = true;
      list.picklist.refresh();
    }
    form.addEventListener("picklist:change", function (e) {
      if (e.detail.name === "category" || e.detail.name === "sport") refresh(false);
    });
    refresh(true);
  });

  // ---- Deadline shortcut buttons ([data-deadline-shortcut]) -------------------------------
  (function () {
    function fill(id, value) {
      var field = id && doc.getElementById(id);
      if (!field) return;
      if (field.matches("[data-picklist]")) {
        if (field.picklist) field.picklist.set([value]);
        else field.querySelectorAll('input[type="radio"]').forEach(function (b) { b.checked = b.value === value; });
        return;
      }
      field.value = value;
      field.dispatchEvent(new Event("change", { bubbles: true }));
    }
    doc.addEventListener("click", function (e) {
      var button = e.target.closest && e.target.closest("[data-deadline-shortcut]");
      if (!button) return;
      var data = button.dataset;
      var parts = data.value.split("T");
      fill(data.zoneId, data.zone);
      if (data.inputId) fill(data.inputId, data.value);
      else { fill(data.dateId, parts[0]); fill(data.timeId, parts[1]); }
    });
  })();

  // ---- Documents hub inline saves & deadline bar (form[data-doc-inline], #deadline-bar) ---
  (function () {
    function refreshBar() {
      var bar = doc.getElementById("deadline-bar");
      if (!bar) return;
      var button = bar.querySelector("[data-apply]");
      var n = doc.querySelectorAll('input[type="checkbox"][form="deadline-bar"]:checked').length;
      button.textContent = "Set deadline (" + n + ")"; // not translated
      button.disabled = n === 0;
    }
    function wire() {
      doc.querySelectorAll("form[data-doc-inline]").forEach(function (form) {
        if (form.dataset.docInlineReady) return;
        form.dataset.docInlineReady = "1";
        form.addEventListener("change", function (e) {
          if (e.target.type !== "search") form.requestSubmit();
        });
        form.querySelectorAll("[data-inline-fallback]").forEach(function (b) { b.hidden = true; });
      });
      refreshBar();
    }
    doc.addEventListener("change", function (e) {
      var t = e.target;
      if (t.matches && t.matches('input[type="checkbox"][form="deadline-bar"]')) refreshBar();
      if (t.matches && t.matches("[data-select-rows]")) window.setTimeout(refreshBar, 0);
    });
    doc.addEventListener("content:swapped", wire);
    wire();
  })();

  // ---- Badges PDF preview auto-refresh (#badge-settings) ----------------------------------
  (function () {
    var form = doc.getElementById("badge-settings");
    if (!form) return;
    var picker = doc.getElementById("badge-picker");
    var picks = doc.getElementById("badge-picks");
    var single = doc.getElementById("id_one_per_page");
    var paperControls = doc.getElementById("badge-paper-controls");
    var count = doc.getElementById("badge-count");
    var open = doc.querySelector('button[form="badge-settings"]');
    var total = picks.value ? picks.value.split(",").length : 0;
    var timer = null;
    function refresh() {
      clearTimeout(timer);
      paperControls.hidden = paperControls.disabled = single.checked;
      var chosen = picks.value ? picks.value.split(",").length : 0;
      open.disabled = !chosen || !form.checkValidity();
      if (!chosen) { count.textContent = "Select at least one badge."; return; } // not translated
      count.textContent = chosen + " of " + total + " selected"; // not translated
      if (!form.checkValidity()) {
        count.textContent += " · Check the badge and paper dimensions."; // not translated
        return;
      }
      timer = setTimeout(function () { form.requestSubmit(); }, 400);
    }
    picker.addEventListener("picklist:change", function (e) {
      picks.value = e.detail.values.join(",");
      refresh();
    });
    form.addEventListener("input", refresh);
    refresh();
  })();

  // ---- Volunteer availability times ([data-availability]) ---------------------------------
  doc.querySelectorAll("[data-availability]").forEach(function (root) {
    root.classList.add("is-enhanced");
    root.querySelectorAll("[data-avail-day]").forEach(function (row) {
      var tick = row.querySelector('input[type="checkbox"]');
      var span = row.querySelector("[data-avail-span]");
      var whole = row.querySelector("[data-avail-whole]");
      var fromTo = row.querySelector("[data-avail-from-to]");
      var box = row.querySelector("[data-avail-times-box]");
      var inputs = box.querySelectorAll("input");
      whole.name = fromTo.name = "avail-mode-" + tick.value;
      var withTimes = Array.prototype.some.call(inputs, function (i) {
        return i.value || i.getAttribute("aria-invalid") === "true";
      });
      fromTo.checked = withTimes;
      whole.checked = !withTimes;
      function update(focusFrom) {
        var show = tick.checked && fromTo.checked;
        span.hidden = !tick.checked;
        box.hidden = !show;
        inputs.forEach(function (i) { i.disabled = !show; });
        if (show && focusFrom) inputs[0].focus();
      }
      tick.addEventListener("change", function () { update(false); });
      whole.addEventListener("change", function () { update(false); });
      fromTo.addEventListener("change", function () { update(true); });
      update(false);
    });
  });
})();
