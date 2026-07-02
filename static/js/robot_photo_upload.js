(() => {
  "use strict";

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach((form) => {
      form.dataset.robotPhotoReady = "1";
    });
  });
})();
