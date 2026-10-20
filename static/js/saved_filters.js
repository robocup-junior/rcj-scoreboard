// Progressive enhancement for the saved filter bar (templates/_saved_filter_bar.html).
//
// A <select> change submits the form at once; typing in the name box submits 400 ms after the
// last keystroke. The edited field's name travels as ?focus=, which the page renders back as the
// `autofocus` attribute, and the caret is put at the end of the text. Without this script the
// visible "Filter" button still submits the form.
(function () {
  "use strict";

  var DEBOUNCE_MS = 400;

  var form = document.querySelector("form[data-saved-filter]");
  if (!form) return;

  var button = form.querySelector("[data-filter-submit]");
  if (button) button.hidden = true;

  function submit(field) {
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

  var timer = null;
  form.addEventListener("change", function (event) {
    if (event.target.tagName === "SELECT") submit(event.target);
  });
  form.addEventListener("input", function (event) {
    var field = event.target;
    if (field.tagName !== "INPUT" || field.type !== "search") return;
    clearTimeout(timer);
    timer = setTimeout(function () {
      submit(field);
    }, DEBOUNCE_MS);
  });

  var focused = form.querySelector("[autofocus]");
  if (focused && typeof focused.setSelectionRange === "function" && focused.value) {
    var end = focused.value.length;
    focused.setSelectionRange(end, end);
  }
})();
