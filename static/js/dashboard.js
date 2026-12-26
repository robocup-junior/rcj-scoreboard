// The staff dashboard's "All to-dos" links open the folded to-do card they point at. A link
// followed from elsewhere (#todo-dashboard) opens it too, after cards_remember.js has run.
(function () {
  "use strict";

  function open() {
    var card = document.getElementById("todo-all");
    if (card) card.open = true;
  }

  document.addEventListener("click", function (event) {
    if (event.target.closest && event.target.closest("[data-open-todos]")) open();
  });

  window.addEventListener("load", function () {
    if (location.hash === "#todo-dashboard") open();
  });
})();
