// Shared by the template editor and the review page: [data-open-dialog="<id>"] opens that
// <dialog> as a modal, [data-close-dialog] inside a dialog closes it.
(function () {
  "use strict";
  document.querySelectorAll("[data-open-dialog]").forEach(function (link) {
    link.addEventListener("click", function (event) {
      event.preventDefault();
      var dialog = document.getElementById(link.dataset.openDialog);
      if (dialog && dialog.showModal) dialog.showModal();
    });
  });
  document.querySelectorAll("dialog [data-close-dialog]").forEach(function (button) {
    button.addEventListener("click", function () {
      button.closest("dialog").close();
    });
  });
})();
