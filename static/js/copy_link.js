// One Copy button for every link (CON-15): <button data-copy-text="https://...">Copy</button>.
// The button says "Copied" for two seconds. Join links (join_link.js) use the same wording.
(function () {
  "use strict";
  document.addEventListener("click", function (e) {
    var button = e.target.closest && e.target.closest("[data-copy-text]");
    if (!button || !navigator.clipboard) return;
    navigator.clipboard.writeText(button.getAttribute("data-copy-text")).then(function () {
      var was = button.textContent;
      button.textContent = "Copied";
      setTimeout(function () { button.textContent = was; }, 2000);
    });
  });
})();
