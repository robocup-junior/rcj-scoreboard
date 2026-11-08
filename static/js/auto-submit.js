// Filter forms marked [data-auto-submit] apply themselves when a select or a checkbox
// changes, so a host does not have to hunt for an Apply button. Text inputs still need
// Enter — nobody wants a reload per keystroke. The fallback button is hidden only once
// this runs, so a browser without JS keeps a way to submit.
(function () {
  "use strict";

  function init(root) {
    root.querySelectorAll("form[data-auto-submit]").forEach(setup);
  }

  function setup(form) {
    if (form.dataset.autoSubmitReady) return;
    form.dataset.autoSubmitReady = "1";
    form.addEventListener("change", function (event) {
      if (event.target.closest("[data-pl-popover]")) return; // applies when the pick list closes
      if (event.target.matches('select, input[type="checkbox"], input[type="radio"]')) {
        form.requestSubmit();
      }
    });
    form.querySelectorAll("[data-auto-submit-fallback]").forEach(function (button) {
      button.hidden = true;
    });
  }

  init(document);
  document.addEventListener("content:swapped", function () { init(document); }); // tab_swap.js
})();
