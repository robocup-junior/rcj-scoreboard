/* Date and time boxes open their picker on the tournament's first day when they are empty,
 * not on today's month (a past or distant event would need many clicks). While the box has
 * focus it holds that day so the browser opens there; if the host leaves without choosing
 * anything, or submits the form, the box is emptied again, so nothing is saved by accident.
 * The first day comes from an element carrying data-tournament-start="YYYY-MM-DD". */
(function () {
  "use strict";
  var marker = document.querySelector("[data-tournament-start]");
  var day = marker && /^\d{4}-\d{2}-\d{2}$/.test(marker.getAttribute("data-tournament-start"))
    ? marker.getAttribute("data-tournament-start") : "";
  if (!day) return;

  function seedable(el) {
    return el && el.tagName === "INPUT" && !el.disabled && !el.readOnly
      && (el.type === "datetime-local" || el.type === "date")
      && !el.hasAttribute("data-no-seed") && !el.value;
  }

  function clear(el) {
    if (el.getAttribute("data-seeded") === "1") {
      el.removeAttribute("data-seeded");
      el.value = "";
    }
  }

  document.addEventListener("focusin", function (event) {
    var el = event.target;
    if (!seedable(el)) return;
    el.value = el.type === "date" ? day : day + "T09:00";
    el.setAttribute("data-seeded", "1");
  });
  document.addEventListener("focusout", function (event) {
    if (event.target.tagName === "INPUT") clear(event.target);
  });
  // A change (typing or picking; our own seeding fires no event) keeps the value.
  ["input", "change"].forEach(function (name) {
    document.addEventListener(name, function (event) {
      if (event.target.tagName === "INPUT") {
        event.target.removeAttribute("data-seeded");
      }
    }, true);
  });
  document.addEventListener("submit", function (event) {
    event.target.querySelectorAll("input[data-seeded]").forEach(clear);
  }, true);
})();
