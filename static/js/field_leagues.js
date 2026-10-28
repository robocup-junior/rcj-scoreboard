// Field form (templates/field/form.html): while "Any league" is chosen the
// league checkboxes are disabled, so they are not submitted and the server
// stores an empty set. Without this script the server rejects the mix instead.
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
