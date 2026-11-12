// "Publish this one too?" (templates/soccer/_publish_prompt.html): a modal <dialog> that stays
// until the host answers. showModal() makes the page behind inert and keeps Tab inside.
(function () {
  "use strict";
  var dialog = document.getElementById("publish-prompt");
  if (!dialog || typeof dialog.showModal !== "function") return;
  // The question must be answered, so Escape does not dismiss it.
  dialog.addEventListener("cancel", function (e) { e.preventDefault(); });
  dialog.close();
  dialog.showModal();
  var first = dialog.querySelector("button");
  if (first) first.focus();
})();
