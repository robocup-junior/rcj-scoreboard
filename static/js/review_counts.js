// How many of each document a Document reviewer can review (people/_review_counts.html): shows
// the rows of the Document reviewer roles picked in the ranked picker (and the join link's), and
// the section only while one is picked. Without this file every row shows, with a note.
(function () {
  "use strict";

  var section = document.querySelector("[data-review-counts]");
  if (!section) return;
  var card = section.closest(".card-block") || section;
  var say = window.cardNotice(card, section.dataset.notice);
  var found = window.cardPicker(section, update);
  var always = (section.dataset.always || "").split(" ").filter(Boolean);
  var rows = Array.prototype.slice.call(section.querySelectorAll("[data-review-roles]"));
  section.classList.add("is-enhanced");

  // The ids of the picked roles: a rank input with a number (ranked_picker.js numbers the picked
  // list and blanks the others).
  function picked() {
    var ids = always.slice();
    if (found.picker) {
      found.picker.querySelectorAll('input[name^="' + found.prefix + '"]').forEach(function (rank) {
        if (rank.value) ids.push(rank.name.slice(found.prefix.length));
      });
    }
    return ids;
  }

  function update() {
    var ids = picked();
    var any = false;
    rows.forEach(function (row) {
      var show = row.dataset.reviewRoles.split(" ").some(function (id) {
        return ids.indexOf(id) !== -1;
      });
      row.hidden = !show;
      // A hidden number is ignored by the server and must not block the browser's checks.
      row.querySelectorAll("input").forEach(function (input) { input.disabled = !show; });
      any = any || show;
    });
    card.hidden = !any;
    say(any);
  }

  update();
})();
