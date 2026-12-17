// The tile library's bulk bar: "Set rule sets…" opens its dialog, Cancel closes it. Delegated on the
// document, because the page region is swapped in place when the filters change (tab_swap.js).
(function () {
  "use strict";
  document.addEventListener("click", function (event) {
    var opener = event.target.closest && event.target.closest("#tiles-bulk [data-open-dialog]");
    if (opener) {
      var dialog = document.getElementById(opener.dataset.openDialog);
      if (dialog && dialog.showModal && !dialog.open) dialog.showModal();
      return;
    }
    var closer = event.target.closest && event.target.closest("#tiles-bulk dialog [data-close-dialog]");
    if (closer) closer.closest("dialog").close();
  });
})();
