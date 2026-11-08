/* Scroll hints (#386): show an arrow on an edge while there is more to see past it.
   Containers (.table-wrap, .progress-table-wrap, .mre-rows) get has-more-{top,bottom,left,right}
   toggled from their scroll position; the arrows are decorative siblings in a .scroll-frame.
   The page itself is watched with an IntersectionObserver on a sentinel above the sticky
   .page-actions bar, which then shows its own down arrow. Tapping an arrow scrolls one screen. */
(function () {
  "use strict";
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  function behavior() { return reduce.matches ? "auto" : "smooth"; }
  var SELECTOR = ".table-wrap, .progress-table-wrap, .mre-rows";
  var DIRS = ["top", "bottom", "left", "right"];

  function update(el) {
    var tol = 2;
    var state = {
      top: el.scrollTop > tol,
      bottom: el.scrollTop + el.clientHeight < el.scrollHeight - tol,
      left: el.scrollLeft > tol,
      right: el.scrollLeft + el.clientWidth < el.scrollWidth - tol,
    };
    DIRS.forEach(function (d) { el.classList.toggle("has-more-" + d, state[d]); });
  }

  function arrow(dir, el) {
    var span = document.createElement("span");
    span.className = "scroll-hint scroll-hint-" + dir;
    span.setAttribute("aria-hidden", "true");
    span.textContent = { top: "↑", bottom: "↓", left: "←", right: "→" }[dir];
    span.addEventListener("click", function () {
      var h = el.clientHeight * 0.9, w = el.clientWidth * 0.9;
      var by = { top: [0, -h], bottom: [0, h], left: [-w, 0], right: [w, 0] }[dir];
      if (el.scrollBy) { el.scrollBy({ left: by[0], top: by[1], behavior: behavior() }); }
    });
    return span;
  }

  function setup(el) {
    if (el.dataset.scrollHints || !el.parentNode) { return; }
    el.dataset.scrollHints = "1";
    var frame = document.createElement("div");
    frame.className = "scroll-frame";
    el.parentNode.insertBefore(frame, el);
    frame.appendChild(el);
    DIRS.forEach(function (d) { frame.appendChild(arrow(d, el)); });
    var run = function () { update(el); };
    el.addEventListener("scroll", run, { passive: true });
    if (window.ResizeObserver) {
      var ro = new ResizeObserver(run);
      ro.observe(el);
      if (el.firstElementChild) { ro.observe(el.firstElementChild); }
    }
    window.addEventListener("resize", run);
    run();
  }

  function setupPage() {
    var bar = document.querySelector(".page-actions");
    if (!bar || !("IntersectionObserver" in window)) { return; }
    var sentinel = document.createElement("div");
    sentinel.className = "scroll-sentinel";
    sentinel.setAttribute("aria-hidden", "true");
    bar.parentNode.insertBefore(sentinel, bar);
    var arrowEl = document.createElement("span");
    arrowEl.className = "scroll-hint scroll-hint-page";
    arrowEl.setAttribute("aria-hidden", "true");
    arrowEl.textContent = "↓";
    arrowEl.addEventListener("click", function () {
      window.scrollBy({ top: window.innerHeight * 0.8, behavior: behavior() });
    });
    bar.insertBefore(arrowEl, bar.firstChild);
    new IntersectionObserver(function (entries) {
      var visible = entries[entries.length - 1].isIntersecting;
      bar.classList.toggle("has-more-bottom", !visible);
    }).observe(sentinel);
  }

  function init() {
    document.querySelectorAll(SELECTOR).forEach(setup);
    setupPage();
  }
  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", init); } else { init(); }
  // A page swapped in by tab_swap.js: its scroll containers need their arrows too (setup is idempotent).
  document.addEventListener("content:swapped", function () {
    document.querySelectorAll(SELECTOR).forEach(setup);
  });
})();
