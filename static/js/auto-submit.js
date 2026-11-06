// Filter forms marked [data-auto-submit] apply themselves when a select or a checkbox
// changes, so a host does not have to hunt for an Apply button. Text inputs still need
// Enter — nobody wants a reload per keystroke. The fallback button is hidden only once
// this runs, so a browser without JS keeps a way to submit.
(function () {
  "use strict";

  document.querySelectorAll("form[data-auto-submit]").forEach(function (form) {
    form.addEventListener("change", function (event) {
      if (event.target.closest("[data-pl-popover]")) return; // applies when the pick list closes
      if (event.target.matches('select, input[type="checkbox"], input[type="radio"]')) {
        form.requestSubmit();
      }
    });
    form.querySelectorAll("[data-auto-submit-fallback]").forEach(function (button) {
      button.hidden = true;
    });
  });
})();
