/*
 * The map builder's short guide: a few steps, each pointing at the part of the page it is about
 * (the tool rail, the options row, the grid, the inspector, the Checks), and the shortcuts. It is a
 * non-modal dialog, so the page stays usable while a step is on screen. The steps are the dialog's
 * `[data-guide-step]` sections; a step's `data-tour` is the selector of what it points at.
 *
 * Browser: window.RCJMapGuide.
 */
(function (root) {
  "use strict";

  function create(page) {
    const dialog = page.querySelector("[data-guide]");
    if (!dialog) return { open() {}, close() {} };
    const steps = Array.from(dialog.querySelectorAll("[data-guide-step]"));
    const counter = dialog.querySelector("[data-guide-count]");
    const back = dialog.querySelector("[data-guide-back]");
    const next = dialog.querySelector("[data-guide-next]");
    let at = 0;

    function target() {
      page.querySelectorAll(".is-tour-target").forEach((n) => n.classList.remove("is-tour-target"));
      const selector = steps[at].dataset.tour;
      const node = selector && page.querySelector(selector);
      if (node) node.classList.add("is-tour-target");
    }

    function show(i) {
      at = Math.max(0, Math.min(steps.length - 1, i));
      steps.forEach((s, n) => { s.hidden = n !== at; });
      counter.textContent = "Step " + (at + 1) + " of " + steps.length;
      back.disabled = at === 0;
      next.disabled = at === steps.length - 1;
      target();
    }

    function open() {
      if (!dialog.open) dialog.show();
      show(0);
      next.focus();
    }

    function close() {
      page.querySelectorAll(".is-tour-target").forEach((n) => n.classList.remove("is-tour-target"));
      dialog.close();
    }

    back.addEventListener("click", () => show(at - 1));
    next.addEventListener("click", () => show(at + 1));
    dialog.querySelector("[data-guide-close]").addEventListener("click", close);
    dialog.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { event.preventDefault(); close(); }
    });
    page.querySelectorAll("[data-guide-open]").forEach((b) => b.addEventListener("click", open));
    return { open, close };
  }

  root.RCJMapGuide = { create };
})(this);
