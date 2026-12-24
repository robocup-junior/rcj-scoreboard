// Shared by the template editor, the review page and a stage's rules: [data-open-dialog="<id>"]
// opens that <dialog> as a modal, [data-close-dialog] inside a dialog closes it. A
// dialog[data-open-on-load="<query parameter>"] opens with the page; the parameter that asked for it
// leaves the address, so a later reload or Save does not open it again.
(function () {
  "use strict";
  document.querySelectorAll("[data-open-dialog]").forEach(function (link) {
    link.addEventListener("click", function (event) {
      event.preventDefault();
      var dialog = document.getElementById(link.dataset.openDialog);
      if (dialog && dialog.showModal) dialog.showModal();
    });
  });
  var asked = document.querySelector("dialog[data-open-on-load]");
  if (asked && asked.showModal) {
    asked.showModal();
    var url = new URL(window.location.href);
    url.searchParams.delete(asked.dataset.openOnLoad);
    window.history.replaceState(window.history.state, "", url);
  }
  document.querySelectorAll("dialog [data-close-dialog]").forEach(function (button) {
    button.addEventListener("click", function () {
      button.closest("dialog").close();
    });
  });
})();
