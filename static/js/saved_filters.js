// Progressive enhancement for the saved filter bar (templates/_saved_filter_bar.html).
//
// A <select> change submits the form at once. The name box submits on Enter, or when it loses
// focus after an edit (its "change" event): submitting while the user is still typing reloads
// the page and drops the keys typed during the reload. The edited field's name travels as
// ?focus=, which the page renders back as the `autofocus` attribute, and the caret is put at
// the end of the text. Without this script the visible "Filter" button submits the form.
(function () {
  "use strict";

  function setup(form) {
    if (form.dataset.savedFilterReady) return;
    form.dataset.savedFilterReady = "1";

    var button = form.querySelector("[data-filter-submit]");
    if (button) button.hidden = true;

    var submitting = false;
    function submit(field) {
      if (submitting) return; // Enter can also fire "change"; submit once
      submitting = true;
      var focus = form.querySelector('input[name="focus"]');
      if (!focus) {
        focus = document.createElement("input");
        focus.type = "hidden";
        focus.name = "focus";
        form.appendChild(focus);
      }
      focus.value = field.name;
      form.submit();
    }

    function isSearch(field) {
      return field.tagName === "INPUT" && field.type === "search";
    }

    form.addEventListener("change", function (event) {
      var field = event.target;
      if (field.closest("[data-pl-popover]")) return; // a pick list applies when it closes
      var picks = field.tagName === "INPUT" && (field.type === "checkbox" || field.type === "date");
      if (field.tagName === "SELECT" || isSearch(field) || picks) submit(field);
    });
    form.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && isSearch(event.target) && !event.target.closest("[data-pl-popover]")) {
        event.preventDefault();
        submit(event.target);
      }
    });

    var focused = form.querySelector("[autofocus]");
    if (focused && typeof focused.setSelectionRange === "function" && focused.value) {
      var end = focused.value.length;
      focused.setSelectionRange(end, end);
    }
  }

  function init() {
    var form = document.querySelector("form[data-saved-filter]");
    if (form) setup(form);
  }

  init();
  document.addEventListener("content:swapped", init); // a page swapped in by tab_swap.js
})();
