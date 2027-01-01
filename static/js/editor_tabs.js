// The tab panels of the document, template and interview editors (General / Blocks / Rubric) and
// of the Rescue Runs page (Generate / Import CSV). A panel is any element with a data-tab-<key>
// attribute. The panels are parts of one form, so unsaved edits survive a switch and one Save
// sends every tab. Switching never navigates; the URL follows with ?tab= so a reload or a failed
// save reopens the same tab.
(function () {
  "use strict";

  function show(nav, key) {
    const form = document.getElementById("document-config-form") || document;
    const panel = form.querySelector("[data-tab-" + key + "]");
    if (!panel) return false;
    nav.querySelectorAll("a[data-tab]").forEach(function (link) {
      const on = link.dataset.tab === key;
      link.classList.toggle("active", on);
      if (on) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
      const other = form.querySelector("[data-tab-" + link.dataset.tab + "]");
      if (other) other.hidden = !on;
    });
    // The "Update <tab> from template" button of the action row follows the tab.
    form.querySelectorAll("[data-update-tab]").forEach(function (button) {
      button.hidden = button.dataset.updateTab !== key;
    });
    const url = new URL(location.href);
    url.searchParams.set("tab", key);
    history.replaceState(history.state, "", url);
    return true;
  }

  // A failed save reopens on the first tab with an error: make the URL say so.
  const shown = document.querySelector('nav.page-tabs[data-tabs="panels"] a[data-tab][aria-current]');
  if (shown) {
    const url = new URL(location.href);
    if ((url.searchParams.get("tab") || "general") !== shown.dataset.tab) {
      url.searchParams.set("tab", shown.dataset.tab);
      history.replaceState(history.state, "", url);
    }
  }

  // tab_swap.js runs this again after a filter change: add the listeners once per document.
  if (document.documentElement.dataset.editorTabsWired) return;
  document.documentElement.dataset.editorTabsWired = "1";

  document.addEventListener("click", function (event) {
    const link = event.target.closest('nav.page-tabs[data-tabs="panels"] a[data-tab]');
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (show(link.closest("nav"), link.dataset.tab)) event.preventDefault();
  });

  // An error-summary link to a field on another tab opens that tab first.
  document.addEventListener("click", function (event) {
    const link = event.target.closest("a.jump-link");
    if (!link) return;
    const target = document.getElementById(decodeURIComponent(link.hash.slice(1)));
    const keyOf = function (el) { return el.getAttributeNames().find(function (n) { return n.indexOf("data-tab-") === 0; }); };
    let panel = target && target.parentElement;
    while (panel && !keyOf(panel)) panel = panel.parentElement;
    const nav = document.querySelector('nav.page-tabs[data-tabs="panels"]');
    if (panel && nav && panel.hidden) {
      const key = keyOf(panel).slice(9);
      show(nav, key);
    }
  });
})();
