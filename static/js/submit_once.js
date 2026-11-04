// A submit button marked data-submit-once is disabled right after the form is sent, so a
// second click (or a double click) cannot send it twice. Disabled in the next tick: a
// disabled submitter would drop its own name, value and formaction from the request.
document.addEventListener("submit", function (event) {
  var button = event.submitter;
  if (!button || !button.hasAttribute("data-submit-once")) return;
  window.setTimeout(function () {
    button.disabled = true;
  }, 0);
});
