// "Call votes" of a regional committee (templates/regional/election_new.html): the button says
// how many votes are ticked.
(function () {
  "use strict";

  function init() {
    const form = document.querySelector("[data-call-votes]");
    if (!form) return;
    const button = form.querySelector("[data-announce]");
    const boxes = form.querySelectorAll('input[name="votes"]');
    function show() {
      const ticked = Array.from(boxes).filter((box) => box.checked).length;
      button.textContent = ticked === 1 ? "Announce 1 vote" : "Announce " + ticked + " votes";
      button.disabled = ticked === 0;
    }
    form.addEventListener("change", show);
    show();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
