// Shows a box only while a choice has a given value (settings form: the Slot manager season,
// templates/tournament/_settings_fields.html). Markup: data-reveal-when="<field name>"
// data-reveal-value="<value>" on the box. The server renders it hidden for any other value and a
// <noscript> rule shows it without this script, so it only ever adds the toggle. The radio of
// the revealing value gets aria-controls; the box sits in an aria-live region, so the field is
// announced when it opens, and the tab order already leads on into it.
(function () {
  "use strict";

  function chosen(name) {
    var box = document.querySelector('input[name="' + name + '"]:checked');
    return box ? box.value : "";
  }

  function sync() {
    document.querySelectorAll("[data-reveal-when]").forEach(function (box) {
      var name = box.dataset.revealWhen;
      box.hidden = chosen(name) !== box.dataset.revealValue;
      document.querySelectorAll('input[name="' + name + '"]').forEach(function (input) {
        if (input.value === box.dataset.revealValue && box.id) input.setAttribute("aria-controls", box.id);
      });
    });
  }

  document.addEventListener("change", function (event) {
    if (event.target.matches && event.target.matches("input")) sync();
  });
  sync();
})();
