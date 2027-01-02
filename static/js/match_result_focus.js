// Arriving at #result (the top-bar jump box) puts the cursor in the home score.
(function () {
  if (location.hash !== "#result") return;
  // After load and one frame: the browser's own jump to the anchor can drop the focus.
  window.addEventListener("load", function () {
    requestAnimationFrame(function () {
      const home = document.querySelector('input[name="home_goals"]:not(:disabled)');
      if (!home) return;
      home.focus({ preventScroll: true });
      home.select();
      // The form posts to the page's own URL: a refused save must not come back here and take
      // the focus from its error box or question.
      history.replaceState(history.state, "", location.pathname + location.search);
    });
  });
})();
