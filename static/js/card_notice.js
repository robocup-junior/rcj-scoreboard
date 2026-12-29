// The notice under the wishes that says a card appeared (people/_application_cards.html): a line in
// the live region [data-card-notices] ("Referee questions added below. Go to them"), so a screen
// reader hears it. The link focuses the card's title; on a phone the line is scrolled into view.
// Shared by referee_card.js and review_counts.js, which load after this file, with the lookup of the
// ranked picker they follow (window.cardPicker).
window.cardNotice = function (card, text) {
  "use strict";

  var notices = document.querySelector("[data-card-notices]");
  if (!notices) return function () {};
  var line = document.createElement("p");
  line.className = "form-text mb-0";
  notices.appendChild(line);

  // ``on``: the card is shown. The first call (page load) says nothing aloud, later changes do.
  var was = null;
  return function (on) {
    if (on === was) return;
    var announce = was !== null;
    was = on;
    line.textContent = "";
    if (!on) return;
    line.appendChild(document.createTextNode(text + " "));
    var link = document.createElement("a");
    link.href = "#" + card.id;
    link.textContent = gettext("Go to them");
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
  };
};

// The ranked picker of the wishes that a card (``section``, with data-picker: the picker's field name)
// follows: ``{prefix, picker}`` (``picker`` is null without one), and ``update`` runs after
// ranked_picker.js has moved a row and renumbered the inputs. A rank input with a number is a
// picked role: its name is ``prefix`` and the role's id.
window.cardPicker = function (section, update) {
  "use strict";

  var prefix = section.dataset.picker ? section.dataset.picker + "_" : "";
  var picker = null;
  if (prefix) {
    var input = document.querySelector('[data-ranked-picker] input[name^="' + prefix + '"]');
    picker = input && input.closest("[data-ranked-picker]");
  }
  if (picker) {
    picker.addEventListener("click", function () { setTimeout(update, 0); });
    picker.addEventListener("input", update);
  }
  return { prefix: prefix, picker: picker };
};
