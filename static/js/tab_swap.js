// Switching the Documents tabs (Documents, Status, Reviewers, Templates) without a page load.
//
// A click on a link of a nav.doc-tabs[data-tabs="pages"] fetches that page, replaces the
// [data-swap-root] region (heading, actions and content), the breadcrumbs and the title, and
// pushes the URL. Back/Forward swap the same way. Anything unusual (a modifier key, a middle
// click, a non-OK or non-HTML answer, a page without the region such as a login page, a network
// error) falls back to a normal navigation to the same URL.
//
// The new region's <script>s are re-created so they run; `content:swapped` is dispatched on
// `document` afterwards (detail.root = the new region) for the global scripts that set
// themselves up on load (pick lists, saved filters, auto-submit, deadlines, scroll hints).
// The editors' tabs (data-tabs="panels") are not handled here; editor_tabs.js switches panels.
(function () {
  "use strict";

  var ROOT = "[data-swap-root]";
  var latest = 0;

  function plain(event) {
    return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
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

  function apply(doc, next) {
    var current = document.querySelector(ROOT);
    var node = document.importNode(next, true);
    current.replaceWith(node);
    document.title = doc.title;
    var crumbs = document.querySelector("[data-swap-crumbs]");
    var newCrumbs = doc.querySelector("[data-swap-crumbs]");
    if (crumbs && newCrumbs) crumbs.innerHTML = newCrumbs.innerHTML;
    // Flash messages the fetched page consumed belong on screen, and old ones are gone.
    var wrap = document.querySelector(".messages-wrap");
    var newWrap = doc.querySelector(".messages-wrap");
    if (wrap) wrap.remove();
    if (newWrap) node.before(document.importNode(newWrap, true));
    runScripts(node);
    document.dispatchEvent(new CustomEvent("content:swapped", { detail: { root: node } }));
    var active = node.querySelector('nav.doc-tabs[data-tabs="pages"] a[aria-current]');
    if (active) active.focus({ preventScroll: true });
  }

  function go(href, push) {
    var ticket = ++latest;
    fetch(href, { credentials: "same-origin", headers: { "X-Requested-With": "tab-swap" } })
      .then(function (response) {
        var type = response.headers.get("Content-Type") || "";
        if (!response.ok || type.indexOf("text/html") !== 0) throw new Error("not a page");
        return response.text().then(function (text) { return { url: response.url, text: text }; });
      })
      .then(function (page) {
        if (ticket !== latest) return; // a newer click won
        var doc = new DOMParser().parseFromString(page.text, "text/html");
        var next = doc.querySelector(ROOT);
        if (!next || !document.querySelector(ROOT)) throw new Error("no swap region");
        apply(doc, next);
        if (push) {
          history.pushState({ tabSwap: true }, "", page.url);
          window.scrollTo(0, 0);
        }
      })
      .catch(function () {
        if (ticket === latest) location.assign(href);
      });
  }

  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || !plain(event)) return;
    var link = event.target.closest('nav.doc-tabs[data-tabs="pages"] a[href]');
    if (!link || link.target || link.hasAttribute("download")) return;
    var url = new URL(link.href, location.href);
    if (url.origin !== location.origin || !document.querySelector(ROOT)) return;
    event.preventDefault();
    go(url.href, true);
  });

  // The first page of a run of swaps is a history entry that must be swappable back to.
  if (document.querySelector('nav.doc-tabs[data-tabs="pages"]')) {
    history.replaceState({ tabSwap: true }, "", location.href);
  }

  window.addEventListener("popstate", function (event) {
    if (event.state && event.state.tabSwap) go(location.href, false);
  });
})();
