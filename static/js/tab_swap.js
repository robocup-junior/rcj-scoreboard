// Page updates without a page load: the Documents tabs and every GET filter form.
//
// The region is [data-swap-root] (tournament pages: heading, actions and content) or, on a page
// without one, <main class="main">. Either way the fetched page's region replaces the current one,
// plus the breadcrumbs and the title; anything unusual (a modifier key, a middle click, a non-OK
// or non-HTML answer, a page without a matching region such as a login page, a network error)
// falls back to a normal navigation to the same URL.
//
// 1. Tabs: a click on a link of a nav.page-tabs[data-tabs="pages"] pushes the URL and scrolls to
//    the top. Back/Forward swap the same way.
// 2. Filters: a GET form marked [data-saved-filter], [data-auto-submit] or [data-filter-swap], or
//    holding a filter-bar pick list ([data-pl-filter]), that submits to its own page is fetched and
//    swapped, and the URL is replaced (no history entry per keystroke). A link marked [data-filter-swap] (a chip's
//    remove link, "Clear filters") does the same. Everything that applies a filter ends in a
//    "submit" event (requestSubmit), so this is the one place that needs to know. The focused field
//    keeps focus and caret, text typed while the request was in flight is kept (and sent next),
//    and an open pick list popover stays open. The scroll position is left alone.
// 3. Layouts: a link marked [data-view-swap] (the Table/Grid switch on Everyone) fetches the same
//    page in another layout and swaps only the [data-swap-part] around it; the URL is pushed, so
//    Back/Forward and a reload show the same layout. The scroll position is left alone.
//
// The new region's <script>s are re-created so they run; `content:swapped` is dispatched on
// `document` afterwards (detail.root = the new region) for the global scripts that set
// themselves up on load (pick lists, saved filters, auto-submit, deadlines, scroll hints).
// The editors' tabs (data-tabs="panels") are not handled here; editor_tabs.js switches panels.
(function () {
  "use strict";

  var FILTER_FORM = "form[data-saved-filter], form[data-auto-submit], form[data-filter-swap]";
  var latest = 0;
  var inflight = null;

  function plain(event) {
    return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
  }

  // part: the name of a [data-swap-part] to swap instead of the whole region.
  function region(doc, part) {
    if (part) return doc.querySelector('[data-swap-part="' + CSS.escape(part) + '"]');
    return doc.querySelector("[data-swap-root]") || doc.querySelector("main.main");
  }

  function runScripts(root) {
    root.querySelectorAll("script").forEach(function (old) {
      var script = document.createElement("script");
      for (var i = 0; i < old.attributes.length; i++) {
        script.setAttribute(old.attributes[i].name, old.attributes[i].value);
      }
      script.async = false; // keep the order of the page's own scripts
      script.textContent = old.textContent;
      old.replaceWith(script);
    });
  }

  // What the user is on in the region about to go: the focused field with its caret, and the
  // pick list popovers that are open (by their position, which a swap of the same page keeps).
  function snapshot(current) {
    var snap = { field: null, open: [] };
    var el = document.activeElement;
    if (el && el !== document.body && current.contains(el) && el.matches("input, select, textarea, button")) {
      snap.field = { el: el, id: el.id, name: el.name, type: el.type, value: el.value };
      try {
        snap.field.start = el.selectionStart;
        snap.field.end = el.selectionEnd;
      } catch (e) { /* not a text field */ }
    }
    current.querySelectorAll("[data-pl-popover]").forEach(function (pop, i) {
      var panel = pop.querySelector("[data-pl-pop-panel]");
      if (panel && !panel.hidden) snap.open.push(i);
    });
    return snap;
  }

  function find(node, field) {
    if (field.id) {
      var byId = node.querySelector("#" + CSS.escape(field.id));
      if (byId) return byId;
    }
    if (!field.name) return null;
    var matches = node.querySelectorAll('[name="' + CSS.escape(field.name) + '"]');
    var valued = field.type === "checkbox" || field.type === "radio";
    for (var i = 0; i < matches.length; i++) {
      if (matches[i].type === field.type && (!valued || matches[i].value === field.value)) return matches[i];
    }
    return null;
  }

  function restore(node, snap, sent) {
    node.querySelectorAll("[data-pl-popover]").forEach(function (pop, i) {
      if (snap.open.indexOf(i) !== -1 && typeof pop.plOpen === "function") pop.plOpen();
    });
    var field = snap.field;
    if (!field) return;
    var next = find(node, field);
    if (!next) return;
    var textual = /^(text|search|email|tel|url)$/.test(field.type);
    // Keys typed while the request was out are not in the answer: keep them and send them next.
    var typedSince = textual && sent && sent.el === field.el && field.value !== sent.value;
    if (typedSince) next.value = field.value;
    next.focus({ preventScroll: true });
    if (field.start != null && typeof next.setSelectionRange === "function") {
      try {
        var end = Math.min(field.end, next.value.length);
        next.setSelectionRange(Math.min(field.start, end), end);
      } catch (e) { /* a type without a caret */ }
    }
    if (typedSince) next.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function apply(doc, nextRegion, snap, sent, part) {
    var current = region(document, part);
    var node = document.importNode(nextRegion, true);
    current.replaceWith(node);
    document.title = doc.title;
    var crumbs = document.querySelector("[data-swap-crumbs]");
    var newCrumbs = doc.querySelector("[data-swap-crumbs]");
    if (crumbs && newCrumbs) crumbs.innerHTML = newCrumbs.innerHTML;
    if (node.hasAttribute("data-swap-root")) {
      // Flash messages the fetched page consumed belong on screen, and old ones are gone.
      var wrap = document.querySelector(".messages-wrap");
      var newWrap = doc.querySelector(".messages-wrap");
      if (wrap) wrap.remove();
      if (newWrap) node.before(document.importNode(newWrap, true));
    }
    runScripts(node);
    document.dispatchEvent(new CustomEvent("content:swapped", { detail: { root: node } }));
    if (snap) {
      restore(node, snap, sent);
    } else {
      var active = node.querySelector(
        part ? "a[data-view-swap][aria-current]" : 'nav.page-tabs[data-tabs="pages"] a[aria-current]'
      );
      if (active) active.focus({ preventScroll: true });
    }
  }

  // options.push: a new history entry at the top of the page (a tab); options.filter: replace
  // the entry, keep the scroll position and the user's place in the page; options.part: push,
  // swap only that [data-swap-part] and keep the scroll position (a layout switch).
  function go(href, options) {
    var ticket = ++latest;
    if (inflight) inflight.abort();
    inflight = typeof AbortController === "function" ? new AbortController() : null;
    var current = region(document, options.part);
    var sent = null;
    if (options.filter && document.activeElement && current && current.contains(document.activeElement)) {
      sent = { el: document.activeElement, value: document.activeElement.value };
    }
    if (current && (options.filter || options.part)) current.setAttribute("aria-busy", "true");
    fetch(href, {
      credentials: "same-origin",
      headers: { "X-Requested-With": "tab-swap" },
      signal: inflight ? inflight.signal : undefined,
    })
      .then(function (response) {
        var type = response.headers.get("Content-Type") || "";
        if (!response.ok || type.indexOf("text/html") !== 0) throw new Error("not a page"); // not translated
        return response.text().then(function (text) { return { url: response.url, text: text }; });
      })
      .then(function (page) {
        if (ticket !== latest) return; // a newer request won
        if (options.canReplace && !options.canReplace()) {
          current.removeAttribute("aria-busy");
          return;
        }
        var doc = new DOMParser().parseFromString(page.text, "text/html");
        var now = region(document, options.part);
        var next = region(doc, options.part);
        if (!next || !now || next.hasAttribute("data-swap-root") !== now.hasAttribute("data-swap-root")) {
          throw new Error("no swap region"); // not translated
        }
        // The URL changes first: scripts that run on the swap (content:swapped) read it.
        if (options.push) history.pushState({ tabSwap: true }, "", page.url);
        else if (options.filter) history.replaceState(history.state, "", page.url);
        apply(doc, next, options.filter ? snapshot(now) : null, sent, options.part);
        if (options.push && !options.part) window.scrollTo(0, 0);
      })
      .catch(function (error) {
        if (error && error.name === "AbortError") return; // superseded by a newer request
        if (ticket !== latest) return;
        if (options.canReplace) {
          current.removeAttribute("aria-busy");
          window.rcj.toast(gettext("Saved, but the page could not refresh."), { level: "warning" });
        } else {
          location.assign(href);
        }
      });
  }

  // Background refresh after a save, never a navigation. A draft might appear
  // while the GET is in flight, so ask the editor again just before swapping.
  window.rcj.refresh = function (canReplace) {
    go(location.href, { filter: true, canReplace: canReplace });
  };

  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || !plain(event)) return;
    var link = event.target.closest(
      'nav.page-tabs[data-tabs="pages"] a[href], a[data-filter-swap][href], a[data-view-swap][href]'
    );
    if (!link || link.target || link.hasAttribute("download")) return;
    var url = new URL(link.href, location.href);
    if (url.origin !== location.origin) return;
    if (link.hasAttribute("data-filter-swap")) {
      // A chip's remove link, "Clear filters": the same page with other filters.
      var current = region(document);
      if (!current || !current.contains(link) || url.pathname !== location.pathname) return;
      event.preventDefault();
      go(url.href, { filter: true });
      return;
    }
    if (link.hasAttribute("data-view-swap")) {
      // The Table/Grid switch: the same page in another layout, only its part swapped.
      var part = link.closest("[data-swap-part]");
      if (!part || url.pathname !== location.pathname) return;
      event.preventDefault();
      go(url.href, { push: true, part: part.getAttribute("data-swap-part") });
      return;
    }
    if (!document.querySelector("[data-swap-root]")) return;
    event.preventDefault();
    go(url.href, { push: true });
  });

  // A filter form of this page: GET, to this same page, inside the region.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var submitter = event.submitter;
    if (event.defaultPrevented || !form.matches || form.target) return;
    if (!form.matches(FILTER_FORM) && !form.querySelector("[data-pl-filter]")) return;
    if (((submitter && submitter.formMethod) || form.method).toLowerCase() !== "get") return;
    if (submitter && submitter.getAttribute("formaction")) return;
    var current = region(document);
    if (!current || !current.contains(form)) return;
    var url = new URL(form.action, location.href);
    if (url.origin !== location.origin || url.pathname !== location.pathname) return;
    var data;
    try {
      data = submitter ? new FormData(form, submitter) : new FormData(form);
    } catch (e) {
      data = new FormData(form);
    }
    url.search = new URLSearchParams(data).toString();
    event.preventDefault();
    go(url.href, { filter: true });
  });

  // The first page of a run of swaps is a history entry that must be swappable back to.
  if (document.querySelector('nav.page-tabs[data-tabs="pages"], a[data-view-swap]')) {
    history.replaceState({ tabSwap: true }, "", location.href);
  }

  window.addEventListener("popstate", function (event) {
    if (event.state && event.state.tabSwap) go(location.href, {});
  });
})();
