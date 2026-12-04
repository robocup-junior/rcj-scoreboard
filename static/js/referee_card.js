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
  var prefix = section.dataset.picker ? section.dataset.picker + "_" : "";
  var roles = (section.dataset.roles || "").split(" ").filter(Boolean);
  var always = section.hasAttribute("data-always");
  var picker = null;
  if (prefix) {
    var input = document.querySelector('[data-ranked-picker] input[name^="' + prefix + '"]');
    picker = input && input.closest("[data-ranked-picker]");
  }
  var notices = document.querySelector("[data-card-notices]");
  var line = null;
  if (notices && !always) {
    line = document.createElement("p");
    line.className = "form-text mb-0";
    notices.appendChild(line);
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

  function say(on, announce) {
    if (!line) return;
    line.textContent = "";
    if (!on) return;
    line.appendChild(document.createTextNode(section.dataset.notice + " "));
    var link = document.createElement("a");
    link.href = "#" + card.id;
    link.textContent = "Go to them";
    link.addEventListener("click", function (event) {
      // Not the bare #hash: following it would clear the focus the title takes.
      var title = document.getElementById(card.id + "-title");
      if (!title) return;
      event.preventDefault();
      title.tabIndex = -1;
      title.focus();
    });
    line.appendChild(link);
    if (announce && window.matchMedia("(max-width: 760px)").matches) {
      line.scrollIntoView({ block: "nearest" });
    }
  }

  var was = null;
  function update() {
    var on = always || wished();
    card.hidden = !on;
    section.querySelectorAll("input, textarea, button").forEach(function (el) { el.disabled = !on; });
    if (on !== was) say(on && !always, was !== null);
    was = on;
  }

  if (picker) {
    // After ranked_picker.js has moved the row and renumbered the inputs.
    picker.addEventListener("click", function () { setTimeout(update, 0); });
    picker.addEventListener("input", update);
  }
  update();
})();
