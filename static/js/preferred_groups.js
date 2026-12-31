// The volunteer form's league question (people/_application_cards.html): the role picker below lists
// only the roles of the leagues ticked (each row's data-groups), and none before one is ticked. A
// role already added stays in "Your wishes" when the leagues change. Without this file every role
// is listed.
(function () {
  "use strict";

  var card = document.querySelector("[data-preferred-groups]");
  var roles = document.querySelector("[data-league-roles]");
  if (!card || !roles) return;
  var picker = roles.querySelector("[data-ranked-picker]");
  var first = roles.querySelector("[data-pick-league-first]");
  var none = roles.querySelector("[data-no-league-roles]");
  if (!picker) return;

  function update() {
    var ticked = Array.prototype.map.call(
      card.querySelectorAll('input[name$="preferred_groups"]:checked'),
      function (box) { return box.value; }
    );
    var shown = 0;
    picker.querySelectorAll(".ranker-item").forEach(function (item) {
      var fits = (item.dataset.groups || "").split(" ").some(function (group) {
        return ticked.indexOf(group) !== -1;
      });
      var picked = Boolean(item.closest("[data-ranker-picked]"));
      item.hidden = !fits && !picked;
      if (fits || picked) shown += 1;
    });
    picker.hidden = !shown;
    first.hidden = ticked.length > 0 || shown > 0;
    none.hidden = !ticked.length || shown > 0;
  }

  card.addEventListener("change", update);
  card.addEventListener("picklist:change", update);
  // Remove puts a role of another league back: it leaves the list then.
  picker.addEventListener("click", update);
  update();
})();
