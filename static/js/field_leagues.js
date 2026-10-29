// Field form (templates/field/form.html): while "Any league" is chosen the
// league checkboxes are greyed out. Without this script the server ignores
// any boxes left ticked under "Any league" and stores an empty set.
(function () {
  "use strict";

  document.querySelectorAll("[data-field-leagues]").forEach(function (group) {
    var radios = group.querySelectorAll('input[name="scope"]');
    var boxes = group.querySelectorAll('[data-field-leagues-list] input[type="checkbox"]');

    function sync() {
      var any = group.querySelector('input[name="scope"][value="any"]:checked') !== null;
      boxes.forEach(function (box) {
        box.disabled = any;
      });
    }

    radios.forEach(function (radio) {
      radio.addEventListener("change", sync);
    });
    sync();
  });
})();
