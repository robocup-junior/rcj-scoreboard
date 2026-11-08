// Filter forms marked [data-auto-submit] apply themselves: a select, a checkbox, a radio or a date
// when it changes, a search or text box ~300 ms after the last keystroke (or at once on Enter), so
// nobody has to hunt for an Apply button. A pick list in the form applies itself on tick
// (picklist.js). All of them end in form.requestSubmit(); tab_swap.js catches that submit and
// updates the page in place, keeping the focus and the caret. A form without JS keeps the button
// inside its <noscript>.
(function () {
  "use strict";

  var TYPED = 'input[type="search"], input[type="text"]';

  function init(root) {
    root.querySelectorAll("form[data-auto-submit]").forEach(setup);
  }

  function setup(form) {
    if (form.dataset.autoSubmitReady) return;
    form.dataset.autoSubmitReady = "1";
    var timer = null;
    function submit() {
      clearTimeout(timer);
      form.requestSubmit();
    }
    form.addEventListener("change", function (event) {
      if (event.target.closest("[data-pl-popover]")) return; // the pick list submits itself
      if (event.target.matches('select, input[type="checkbox"], input[type="radio"], input[type="date"]')) {
        submit();
      }
    });
    form.addEventListener("input", function (event) {
      var box = event.target;
      if (!box.matches(TYPED) || box.closest("[data-pl-popover]")) return;
      clearTimeout(timer);
      timer = setTimeout(submit, 300);
    });
    form.addEventListener("keydown", function (event) {
      var box = event.target;
      if (event.key === "Enter" && box.matches(TYPED) && !box.closest("[data-pl-popover]")) {
        event.preventDefault();
        submit();
      }
    });
  }

  init(document);
  document.addEventListener("content:swapped", function () { init(document); }); // tab_swap.js
})();
