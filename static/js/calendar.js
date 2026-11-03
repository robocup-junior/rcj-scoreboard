// Calendar page: open the grid scrolled to its first item instead of the hours before it.
(function () {
  "use strict";
  var scroller = document.querySelector("[data-cal-scroll]");
  if (!scroller) return;
  var first = scroller.querySelector(".cal-item:not(.cal-overlay)");
  if (!first) return;
  var head = scroller.querySelector(".cal-lanehead");
  var offset = (head ? head.getBoundingClientRect().bottom - scroller.getBoundingClientRect().top : 0) + 8;
  var top = first.offsetTop - offset;
  if (top > 0) scroller.scrollTop = top;
})();
