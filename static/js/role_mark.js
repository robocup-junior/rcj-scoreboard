// The "!" after a volunteer's name ({% role_mark %}, the calendar's cards): why it is there, in a
// bubble on hover, focus or tap. One bubble for the page, position: fixed, because a table that
// scrolls sideways would cut off one placed beside the mark. Delegated on the document, so rows
// that are swapped in keep working.
(function () {
  "use strict";

  var MARK = "[data-role-mark]";
  var bubble = null;
  var shown = null; // the mark the bubble belongs to

  function hide() {
    if (bubble) bubble.remove();
    bubble = shown = null;
  }

  // Under the mark, or above it where the window ends.
  function place() {
    if (!shown) return;
    if (!shown.isConnected) return hide();
    var at = shown.getBoundingClientRect();
    var left = Math.min(at.left, window.innerWidth - bubble.offsetWidth - 8);
    var below = at.bottom + 6;
    var fits = below + bubble.offsetHeight <= window.innerHeight;
    bubble.style.left = Math.max(8, left) + "px";
    bubble.style.top = (fits ? below : at.top - bubble.offsetHeight - 6) + "px";
  }

  function show(mark) {
    hide();
    shown = mark;
    bubble = document.createElement("div");
    bubble.className = "role-mark-bubble";
    bubble.setAttribute("aria-hidden", "true"); // the mark's own label says it
    bubble.textContent = mark.dataset.roleMark;
    (document.fullscreenElement || mark.closest("dialog[open]") || document.body).append(bubble);
    place();
  }

  // Any of these lands on a mark (show it) or elsewhere (close it).
  function follow(event) {
    var mark = event.target.closest && event.target.closest(MARK);
    if (mark) show(mark);
    else hide();
  }
  ["mouseover", "focusin", "click"].forEach(function (type) {
    document.addEventListener(type, follow);
  });
  document.addEventListener("focusout", hide);
  // Follows its mark: tabbing to one outside the window scrolls it into view.
  document.addEventListener("scroll", place, true);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") hide();
  });
})();
