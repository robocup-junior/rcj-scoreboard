// Join form (W-25): "Want to referee" implies "Can referee". Ticking a league under "Want"
// ticks it under "Can" at once, so the page shows what the server will store.
(function () {
  "use strict";
  document.addEventListener("change", function (event) {
    var wanted = event.target;
    if (!wanted.matches || !wanted.matches('input[type="checkbox"][name="wanted_leagues"]')) return;
    if (!wanted.checked) return;
    var can = document.querySelector('input[type="checkbox"][name="leagues"][value="' + CSS.escape(wanted.value) + '"]');
    if (can && !can.checked) {
      can.checked = true;
      can.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
})();
