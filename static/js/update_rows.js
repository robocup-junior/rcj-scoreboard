// The update rows of a person's page (people/_update_row.html). Each row has two or three buttons;
// pressing one records the choice in the row's hidden input (the Save posts it) and, for the button
// that changes a value in the browser (Use this, Put back), fills the field from the row's
// data-fill. Pressing the same button again, or another one, undoes the fill. Nothing is saved
// until Save. A screen reader hears the result in the row's status.
(function () {
  var TEXT = { keep: "Keeping the current value", back: "Putting the old value back", take: "Using their application" };

  function inputs(name) {
    return Array.prototype.slice.call(document.querySelectorAll('[name="' + name.replace(/"/g, '\\"') + '"]'));
  }

  function fire(el) {
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // Sets the inputs of one fill entry and returns what undoes it.
  function applyOne(entry) {
    var undo = [];
    inputs(entry.name).forEach(function (el) {
      var box = el.type === "checkbox" || el.type === "radio";
      if (!box && el.type === "hidden") return;
      var before = box ? el.checked : el.value;
      var after;
      if (box) {
        if ("checked" in entry) { if (el.value !== entry.value) return; after = entry.checked; }
        else if ("values" in entry) after = entry.values.indexOf(el.value) !== -1;
        else after = el.value === entry.value;
      } else {
        after = entry.value;
      }
      if (before === after) return;
      if (box) el.checked = after; else el.value = after;
      undo.push(function () { if (box) el.checked = before; else el.value = before; fire(el); });
      fire(el);
    });
    return undo;
  }

  function setup(row) {
    var hidden = row.querySelector("[data-settle]");
    var buttons = row.querySelectorAll("[data-choice]");
    var status = row.querySelector("[data-status]");
    var fill = [];
    try { fill = JSON.parse(row.getAttribute("data-fill") || "[]"); } catch (e) { fill = []; }
    var undo = [];

    function clear() {
      undo.splice(0).reverse().forEach(function (fn) { fn(); });
      hidden.value = "";
      row.classList.remove("is-settled");
      buttons.forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
      status.textContent = "";
    }

    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        var choice = button.getAttribute("data-choice");
        var again = hidden.value === choice;
        clear();
        if (again) { status.textContent = "Undone"; return; }
        hidden.value = choice;
        row.classList.add("is-settled");
        button.setAttribute("aria-pressed", "true");
        if (choice !== "keep") fill.forEach(function (entry) { undo = undo.concat(applyOne(entry)); });
        status.textContent = TEXT[choice] + ". Nothing is saved until you press Save.";
      });
    });
  }

  document.querySelectorAll("[data-field-update]").forEach(setup);
})();
