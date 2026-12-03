// The referee card of the volunteer form (people/_referee_card.html): shown only while the Soccer
// referee role is picked in the ranked picker (always when the join link enlists referees). A
// hidden card's fields are disabled, so the browser neither checks nor posts them. Without this
// file the card shows, with a note, and the server decides on the posted wishes.
(function () {
  "use strict";

  var section = document.querySelector("[data-referee-card]");
  if (!section) return;
  var prefix = section.dataset.picker ? section.dataset.picker + "_" : "";
  var roles = (section.dataset.roles || "").split(" ").filter(Boolean);
  var always = section.hasAttribute("data-always");
  var picker = null;
  if (prefix) {
    var input = document.querySelector('[data-ranked-picker] input[name^="' + prefix + '"]');
    picker = input && input.closest("[data-ranked-picker]");
  }
  section.classList.add("is-enhanced");

  // A rank input with a number is a picked role (ranked_picker.js numbers the picked list).
  function wished() {
    if (!picker) return false;
    return Array.prototype.some.call(
      picker.querySelectorAll('input[name^="' + prefix + '"]'),
      function (rank) {
        return rank.value && roles.indexOf(rank.name.slice(prefix.length)) !== -1;
      }
    );
  }

  function update() {
    var on = always || wished();
    section.hidden = !on;
    section.querySelectorAll("input, textarea, button").forEach(function (el) { el.disabled = !on; });
  }

  if (picker) {
    // After ranked_picker.js has moved the row and renumbered the inputs.
    picker.addEventListener("click", function () { setTimeout(update, 0); });
    picker.addEventListener("input", update);
  }
  update();
})();
