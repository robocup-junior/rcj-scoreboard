// Shows a box only while a choice has a given value: the Slot manager season on the tournament
// settings, the forfeit side on a match. Markup on the box: data-reveal-when="<field name>"
// data-reveal-value="<value>". A page that wants the box visible without this script renders it
// without `hidden` (a <noscript> rule can show a hidden one); the script only adds the toggle.
// The radio of the revealing value gets aria-controls when the box has an id. Several pages and
// the base template can load this file; the first copy wires the page.
(function () {
  "use strict";
  if (document.documentElement.dataset.revealWired) return;
  document.documentElement.dataset.revealWired = "1";

  function chosen(name) {
    var box = document.querySelector('input[name="' + name + '"]:checked');
    return box ? box.value : "";
  }

  function sync() {
    document.querySelectorAll("[data-reveal-when]").forEach(function (box) {
      var name = box.dataset.revealWhen;
      box.hidden = chosen(name) !== box.dataset.revealValue;
      if (!box.id) return;
      document.querySelectorAll('input[name="' + name + '"]').forEach(function (input) {
        if (input.value === box.dataset.revealValue) input.setAttribute("aria-controls", box.id);
      });
    });
  }

  document.addEventListener("change", function (event) {
    if (event.target.matches && event.target.matches("input")) sync();
  });
  sync();
})();
