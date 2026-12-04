// The notice under the wishes that says a card appeared (people/_application_cards.html): a line in
// the live region [data-card-notices] ("Referee questions added below. Go to them"), so a screen
// reader hears it. The link focuses the card's title; on a phone the line is scrolled into view.
// Shared by referee_card.js and review_counts.js, which load after this file.
window.cardNotice = function (card, text) {
  "use strict";

  var notices = document.querySelector("[data-card-notices]");
  if (!notices) return function () {};
  var line = document.createElement("p");
  line.className = "form-text mb-0";
  notices.appendChild(line);

  // ``on``: the card is shown; ``announce``: say so (not on page load).
  return function (on, announce) {
    line.textContent = "";
    if (!on) return;
    line.appendChild(document.createTextNode(text + " "));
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
  };
};
