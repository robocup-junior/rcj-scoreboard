// The Refereeing card of the volunteer form (people/_referee_card.html): shown only while the Soccer
// referee role is picked in the ranked picker (always when the join link enlists referees). A
// hidden card's fields are disabled, so the browser neither checks nor posts them. When the card
// appears, a line under the wishes says so (a live region, so a screen reader hears it) and links
// to it; on a phone the line is scrolled into view. Without this file the card shows, with a
// note, and the server decides on the posted wishes.
(function () {
  "use strict";

  var section = document.querySelector("[data-referee-card]");
  if (!section) return;
  var card = section.closest(".card-block") || section;
  var roles = (section.dataset.roles || "").split(" ").filter(Boolean);
  var always = section.hasAttribute("data-always");
  var found = window.cardPicker(section, update);
  var say = always ? function () {} : window.cardNotice(card, section.dataset.notice);
  section.classList.add("is-enhanced");

  // A rank input with a number is a picked role (ranked_picker.js numbers the picked list).
  function wished() {
    if (!found.picker) return false;
    return Array.prototype.some.call(
      found.picker.querySelectorAll('input[name^="' + found.prefix + '"]'),
      function (rank) {
        return rank.value && roles.indexOf(rank.name.slice(found.prefix.length)) !== -1;
      }
    );
  }

  function update() {
    var on = always || wished();
    card.hidden = !on;
    section.querySelectorAll("input, textarea, button").forEach(function (el) { el.disabled = !on; });
    say(on);
  }

  update();

  // "Want to referee" implies "Can referee": ticking under Want ticks under Can at once.
  document.addEventListener("change", function (event) {
    var wanted = event.target;
    if (!wanted.matches || !wanted.matches('input[type="checkbox"][name="wanted_leagues"]') || !wanted.checked) return;
    var can = document.querySelector('input[type="checkbox"][name="leagues"][value="' + CSS.escape(wanted.value) + '"]');
    if (can && !can.checked) {
      can.checked = true;
      can.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
})();
