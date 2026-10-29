// Move focus to the "Not saved" summary (templates/_error_summary.html)
// after a failed submit, so the page scrolls to it and screen readers
// announce it instead of the failure going unnoticed below the fold.
(function () {
  "use strict";

  var summary = document.querySelector("[data-error-summary]");
  if (summary) summary.focus();
})();
