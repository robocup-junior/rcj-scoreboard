// How many of each document a Document reviewer can review (people/_review_counts.html): shows
// the rows of the Document reviewer roles picked in the ranked picker (and the join link's), and
// the section only while one is picked. Without this file every row shows, with a note.
(function () {
  "use strict";

  var section = document.querySelector("[data-review-counts]");
  if (!section) return;
  var card = section.closest(".card-block") || section;
  var notices = document.querySelector("[data-card-notices]");
  var line = null;
  if (notices) {
    line = document.createElement("p");
    line.className = "form-text mb-0";
    notices.appendChild(line);
  }
  var was = null;
  var prefix = section.dataset.picker ? section.dataset.picker + "_" : "";
  var always = (section.dataset.always || "").split(" ").filter(Boolean);
  var rows = Array.prototype.slice.call(section.querySelectorAll("[data-review-roles]"));
  var picker = null;
  if (prefix) {
    var input = document.querySelector('[data-ranked-picker] input[name^="' + prefix + '"]');
    picker = input && input.closest("[data-ranked-picker]");
  }
  section.classList.add("is-enhanced");

  // The ids of the picked roles: a rank input with a number (ranked_picker.js numbers the picked
  // list and blanks the others).
  function picked() {
    var ids = always.slice();
    if (picker) {
      picker.querySelectorAll('input[name^="' + prefix + '"]').forEach(function (rank) {
        if (rank.value) ids.push(rank.name.slice(prefix.length));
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
    if (line && any !== was) {
      line.textContent = "";
      if (any) {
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
        if (was !== null && window.matchMedia("(max-width: 760px)").matches) {
          line.scrollIntoView({ block: "nearest" });
        }
      }
    }
    was = any;
  }

  if (picker) {
    // After ranked_picker.js has moved the row and renumbered the inputs.
    picker.addEventListener("click", function () { setTimeout(update, 0); });
    picker.addEventListener("input", update);
  }
  update();
})();
