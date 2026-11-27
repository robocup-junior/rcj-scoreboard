// Filter forms marked [data-auto-submit] apply themselves when a select, a checkbox or a radio
// changes (or any field marked data-submit-on-change, such as a number box), so a host does not
// have to hunt for an Apply button. A form marked
// data-auto-submit="live" (the saved filter bar of the Documents pages) also applies a date when
// it changes and a search or text box ~300 ms after the last keystroke (or at once on Enter). A
// pick list in the form applies itself on tick (picklist.js). All of them end in
// form.requestSubmit(); tab_swap.js catches that submit and updates the page in place, keeping
// the focus and the caret. The fallback button is hidden only once this runs, so a browser
// without JS keeps a way to submit.
(function () {
  "use strict";

  function typed(box) {
    return box.tagName === "INPUT" && (box.type === "search" || box.type === "text");
  }

  function init(root) {
    root.querySelectorAll("form[data-auto-submit]").forEach(setup);
  }

  function setup(form) {
    if (form.dataset.autoSubmitReady) return;
    form.dataset.autoSubmitReady = "1";
    var live = form.getAttribute("data-auto-submit") === "live";
    var timer = null;
    function submit() {
      clearTimeout(timer);
      form.requestSubmit();
    }
    var CHANGED = 'select, input[type="checkbox"], input[type="radio"]' + (live ? ', input[type="date"]' : "") + ", [data-submit-on-change]";
    form.addEventListener("change", function (event) {
      if (event.target.closest("[data-pl-popover]")) return; // the pick list submits itself
      if (event.target.matches(CHANGED)) submit();
    });
    form.querySelectorAll("[data-auto-submit-fallback]").forEach(function (button) {
      button.hidden = true;
    });
    if (!live) return;
    form.addEventListener("input", function (event) {
      var box = event.target;
      if (!typed(box) || box.closest("[data-pl-popover]")) return;
      clearTimeout(timer);
      timer = setTimeout(submit, 300);
    });
    form.addEventListener("keydown", function (event) {
      var box = event.target;
      if (event.key === "Enter" && typed(box) && !box.closest("[data-pl-popover]")) {
        event.preventDefault();
        submit();
      }
    });
  }

  init(document);
  document.addEventListener("content:swapped", function () { init(document); }); // tab_swap.js
})();
