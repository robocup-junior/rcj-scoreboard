// The rule set editor: shows the fields of the chosen way of scoring only, grows and shrinks the
// tables, jumps to a card with a problem (on any tab) and warns before leaving with unsaved edits.
// Without the script every field and blank row is shown and Save still works.
(function () {
  "use strict";
  const form = document.getElementById("rule-editor-form");
  if (!form) return;

  function valueOf(name) {
    const fields = form.querySelectorAll('[name="' + name + '"]');
    const radios = Array.prototype.filter.call(fields, function (f) { return f.type === "radio"; });
    if (radios.length) {
      const on = radios.find(function (r) { return r.checked; });
      return on ? on.value : "";
    }
    return fields.length ? fields[0].value : "";
  }

  function applyShow() {
    form.querySelectorAll("[data-show-name]").forEach(function (el) {
      const value = valueOf(el.dataset.showName);
      el.hidden = el.dataset.showValues !== undefined
        ? el.dataset.showValues.split(",").indexOf(value) < 0
        : !value.startsWith(el.dataset.showPrefix);
    });
  }

  // Tables: the first blank row shows; "Add a row" shows the next one, "Remove" clears a row.
  form.querySelectorAll("[data-rule-rows]").forEach(function (table) {
    const spares = Array.prototype.slice.call(table.querySelectorAll("[data-spare]"));
    const add = table.querySelector("[data-row-add]");
    spares.slice(1).forEach(function (row) { row.hidden = true; });
    add.hidden = spares.length < 2;
    table.querySelectorAll("[data-row-remove]").forEach(function (button) { button.hidden = false; });
    add.addEventListener("click", function () {
      const next = spares.find(function (row) { return row.hidden; });
      if (next) { next.hidden = false; const first = next.querySelector("input:not([type=radio]), button"); if (first) first.focus(); }
      add.hidden = !spares.some(function (row) { return row.hidden; });
    });
    table.addEventListener("click", function (event) {
      const button = event.target.closest("[data-row-remove]");
      if (!button) return;
      const row = button.closest(".rule-row");
      row.querySelectorAll("input").forEach(function (input) {
        if (input.type === "radio" || input.type === "checkbox") input.checked = false;
        else input.value = "";
      });
      row.hidden = true;
      if (!table.querySelector(".rule-row:not([hidden]):not(.rule-row-head)") && spares.length) spares[0].hidden = false;
      add.hidden = !spares.some(function (r) { return r.hidden; });
      applyShow();
      unsaved = true;
    });
  });

  let unsaved = form.hasAttribute("data-unsaved");
  form.addEventListener("input", function (event) { if (event.target.name) unsaved = true; });
  form.addEventListener("change", function (event) {
    if (event.target.name) unsaved = true;
    applyShow();
  });
  form.addEventListener("submit", function () { unsaved = false; });
  window.addEventListener("beforeunload", function (event) {
    if (unsaved) { event.preventDefault(); event.returnValue = ""; }
  });

  // A link to a card with a problem opens its tab and the card.
  document.addEventListener("click", function (event) {
    const link = event.target.closest("a.jump-link");
    if (!link) return;
    const target = document.getElementById(decodeURIComponent(link.hash.slice(1)));
    const panel = target && target.closest("[data-rule-panel]");
    if (!panel) return;
    if (panel.hidden) {
      const tab = document.querySelector('nav.page-tabs a[data-tab="' + panel.dataset.rulePanel + '"]');
      if (tab) tab.click();
    }
    if (target.tagName === "DETAILS") target.open = true;
  });

  // The card just added or moved is opened by the server: bring it into view.
  const focus = form.querySelector("[data-rule-focus]");
  if (focus) {
    const card = focus.closest("details");
    if (card) card.scrollIntoView({ block: "start" });
    const field = focus.querySelector("input:not([type=hidden]):not([type=radio]):not([type=checkbox])");
    if (field) field.focus({ preventScroll: true });
  }
  applyShow();
})();
