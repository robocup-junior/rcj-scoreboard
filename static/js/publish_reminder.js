// The cancel reminder (templates/_publish_reminder.html): the dialog is rendered open so it
// works without JavaScript; here it becomes modal (focus trap, Escape, inert page behind).
(function () {
  "use strict";
  var dialog = document.getElementById("publish-reminder");
  if (!dialog || typeof dialog.showModal !== "function") return;
  dialog.close();
  dialog.showModal();
  var first = dialog.querySelector("[data-publish-reminder-go], [data-publish-reminder-later]");
  if (first) first.focus();
})();
