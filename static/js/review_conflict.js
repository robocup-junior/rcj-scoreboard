// The review page's "I have a conflict with this team" link opens the dialog with the reason box.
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
