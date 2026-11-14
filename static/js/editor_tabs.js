// The General / Blocks / Rubric tabs of the document and template editors. All panels are
// parts of one form, so unsaved edits survive a switch and one Save sends every tab. Switching
// never navigates; the URL follows with ?tab= so a reload or a failed save reopens the same tab.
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
    const panel = target && target.closest("[data-tab-general],[data-tab-blocks],[data-tab-rubric]");
    const nav = document.querySelector('nav.page-tabs[data-tabs="panels"]');
    if (panel && nav && panel.hidden) {
      const key = panel.getAttributeNames().find(function (n) { return n.indexOf("data-tab-") === 0; }).slice(9);
      show(nav, key);
    }
  });

  // The deadline shortcut buttons (documents/_deadline_buttons.html): fill the deadline input
  // and the zone picker, and tell their change listeners.
  document.addEventListener("click", function (event) {
    const button = event.target.closest("[data-deadline-shortcut]");
    if (!button) return;
    const input = document.getElementById(button.dataset.inputId);
    const zone = document.getElementById("id_deadline_zone");
    if (zone) {
      zone.value = button.dataset.zone;
      zone.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (input) {
      input.value = button.dataset.value;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
})();
