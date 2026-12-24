// The ranked picker (core.web.widgets.RankedPicker): progressive enhancement over the number inputs
// <name>_<value>. Without this file the person types ranks; with it the inputs are hidden and
// follow the order of the picked list, which Add / Remove / Up / Down change (keyboard: the
// buttons; focus stays on the moved row).
(function () {
  "use strict";

  function init(root) {
    var picked = root.querySelector("[data-ranker-picked]");
    var available = root.querySelector("[data-ranker-available]");
    var live = root.querySelector("[data-ranker-live]");
    root.classList.add("is-enhanced");

    function sortAvailable() {
      Array.prototype.slice.call(available.children)
        .sort(function (a, b) { return a.dataset.order - b.dataset.order; })
        .forEach(function (li) { available.appendChild(li); });
    }

    function sync() {
      Array.prototype.forEach.call(picked.children, function (li, i) {
        li.querySelector("input").value = i + 1;
        li.querySelector(".ranker-rank").textContent = i + 1;
        li.querySelector("[data-ranker-rank-text]").textContent =
          ", " + interpolate(gettext("choice %(rank)s"), { rank: i + 1 }, true);
      });
      Array.prototype.forEach.call(available.children, function (li) {
        li.querySelector("input").value = "";
        li.querySelector(".ranker-rank").textContent = "";
        li.querySelector("[data-ranker-rank-text]").textContent = "";
      });
      root.classList.toggle("has-picks", picked.children.length > 0);
    }

    root.addEventListener("click", function (event) {
      var button = event.target.closest("[data-ranker]");
      if (!button) return;
      var li = button.closest(".ranker-item");
      var action = button.dataset.ranker;
      var focus = action;
      if (action === "add") { picked.appendChild(li); focus = "remove"; }
      else if (action === "remove") { available.appendChild(li); sortAvailable(); focus = "add"; }
      else if (action === "up" && li.previousElementSibling) picked.insertBefore(li, li.previousElementSibling);
      else if (action === "down" && li.nextElementSibling) picked.insertBefore(li.nextElementSibling, li);
      sync();
      var rank = Array.prototype.indexOf.call(picked.children, li) + 1;
      if (live) {
        live.textContent = interpolate(
          rank ? gettext("%(name)s: choice %(rank)s") : gettext("%(name)s: removed"),
          { name: li.dataset.name, rank: rank },
          true
        );
      }
      var target = li.querySelector('[data-ranker="' + focus + '"]');
      if (target) target.focus();
    });

    // Typed ranks (a form sent back with errors) arrive sorted by the server already.
    sync();
  }

  document.querySelectorAll("[data-ranked-picker]").forEach(init);
})();
