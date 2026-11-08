// Filter forms marked [data-auto-submit] apply themselves when a select or a checkbox
// changes, and ~300 ms after the last keystroke in a search box, so a host does not have to
// hunt for an Apply button. After the reload the search box gets its focus and caret back.
// The fallback button is hidden only once this runs, so a browser without JS keeps a way
// to submit.
(function () {
  "use strict";

  function init(root) {
    root.querySelectorAll("form[data-auto-submit]").forEach(setup);
  }

  function setup(form) {
    if (form.dataset.autoSubmitReady) return;
    form.dataset.autoSubmitReady = "1";
    form.addEventListener("change", function (event) {
      if (event.target.closest("[data-pl-popover]")) return; // the pick list submits itself
      if (event.target.matches('select, input[type="checkbox"], input[type="radio"]')) {
        form.requestSubmit();
      }
    });
    var timer = null;
    form.addEventListener("input", function (event) {
      var box = event.target;
      if (!box.matches('input[type="search"], input[type="text"]') || box.closest("[data-pl-popover]")) return;
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (box.id) sessionStorage.setItem("autoSubmitFocus", box.id);
        form.requestSubmit();
      }, 300);
    });
    var focusId = sessionStorage.getItem("autoSubmitFocus");
    var back = focusId && form.querySelector("#" + focusId);
    if (back) {
      back.focus();
      back.setSelectionRange(back.value.length, back.value.length);
      sessionStorage.removeItem("autoSubmitFocus");
    }
    form.querySelectorAll("[data-auto-submit-fallback]").forEach(function (button) {
      button.hidden = true;
    });
  }

  init(document);
  document.addEventListener("content:swapped", function () { init(document); }); // tab_swap.js
})();
