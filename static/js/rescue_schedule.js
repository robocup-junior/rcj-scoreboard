(function () {
  "use strict";
  document.querySelectorAll("[data-schedule-picker]").forEach((picker) => {
    picker.querySelectorAll("[data-select]").forEach((button) => {
      button.addEventListener("click", () => {
        picker.querySelectorAll('input[type="checkbox"]').forEach((box) => {
          box.checked = button.dataset.select === "all";
        });
      });
    });
  });
})();
