// The "Add fields" form of the Fields page (templates/field/_names_editor.html).
// 1. League chips: the type suggests the leagues set to that field type (green dashed, ticked);
//    a chip the host clicked is theirs and stays when the type changes (ticks win).
//    "Reset leagues to the type's" drops the host's ticks and goes back to the suggestion.
// 2. A live line says what Add will create, numbered on from the highest number in use.
// Without this script the form still works: the chips are plain checkboxes.
(function () {
  "use strict";

  var root = document.querySelector("[data-add-fields]");
  if (!root) return;
  var prefix = root.querySelector("[data-add-prefix]");
  var count = root.querySelector("[data-add-count]");
  var type = root.querySelector("[data-add-type]");
  var will = root.querySelector("[data-add-will]");
  var chips = Array.prototype.slice.call(root.querySelectorAll("[data-add-chips] .field-chip"));
  var used = [];
  try {
    used = JSON.parse(document.getElementById("add-fields-used").textContent) || [];
  } catch (e) {
    used = [];
  }

  function suggested(chip) {
    return type.value !== "other" && chip.dataset.type === type.value;
  }

  function paint() {
    chips.forEach(function (chip) {
      var box = chip.querySelector("input");
      chip.classList.toggle("is-suggested", !box.dataset.touched && suggested(chip));
      chip.classList.toggle("is-ticked", !!box.dataset.touched && box.checked);
    });
  }

  function suggest() {
    chips.forEach(function (chip) {
      var box = chip.querySelector("input");
      if (!box.dataset.touched) box.checked = suggested(chip);
    });
    paint();
    describe();
  }

  function names() {
    var start = (prefix.value || "Field").trim() || "Field";
    var n = parseInt(count.value, 10);
    if (!(n >= 1)) return [];
    var re = new RegExp("^" + start.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + " (\\d+)$");
    var highest = 0;
    used.forEach(function (name) {
      var m = re.exec(name.trim());
      if (m) highest = Math.max(highest, parseInt(m[1], 10));
    });
    var out = [];
    for (var i = 1; i <= n && i <= 60; i++) out.push(start + " " + (highest + i));
    return out;
  }

  function describe() {
    var list = names();
    if (!list.length) {
      will.textContent = "";
      return;
    }
    var shown = list.length > 4 ? list.slice(0, 3).join(", ") + " … " + list[list.length - 1] : list.join(", ");
    var ticked = chips
      .filter(function (c) { return c.querySelector("input").checked; })
      .map(function (c) { return c.textContent.trim(); });
    will.textContent =
      "Will create " + list.length + ": " + shown + " · " +
      (type.options[type.selectedIndex] ? type.options[type.selectedIndex].text : "") +
      " · " + (ticked.length ? ticked.join(", ") : "any league");
  }

  chips.forEach(function (chip) {
    var box = chip.querySelector("input");
    box.addEventListener("change", function () {
      box.dataset.touched = "1";
      paint();
      describe();
    });
  });
  type.addEventListener("change", suggest);
  prefix.addEventListener("input", describe);
  count.addEventListener("input", describe);
  root.querySelector("[data-add-reset]").addEventListener("click", function () {
    chips.forEach(function (chip) {
      delete chip.querySelector("input").dataset.touched;
    });
    suggest();
  });

  // A page shown again after a refusal keeps what the host ticked; a fresh one starts from the type.
  if (!chips.some(function (c) { return c.querySelector("input").dataset.touched; })) suggest();
  else { paint(); describe(); }
})();
