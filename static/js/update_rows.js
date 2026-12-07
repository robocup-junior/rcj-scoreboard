// The update rows of a person's page (people/_update_row.html). A row of the referee's answers has
// Use this and Keep current: Use this fills the Referee card's fields from the row's data-fill, and
// pressing the same button again, or the other one, undoes the fill. Nothing is saved until Save,
// which counts as the decision. A screen reader hears the result in the row's status.
(function () {
  var TEXT = { keep: "Keeping the current value", take: "Using their application" };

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
    var buttons = row.querySelectorAll("[data-choice]");
    var status = row.querySelector("[data-status]");
    var fill = [];
    try { fill = JSON.parse(row.getAttribute("data-fill") || "[]"); } catch (e) { fill = []; }
    var undo = [];

    function clear() {
      undo.splice(0).reverse().forEach(function (fn) { fn(); });
      row.removeAttribute("data-choice");
      row.classList.remove("is-settled");
      buttons.forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
      status.textContent = "";
    }

    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        var choice = button.getAttribute("data-choice");
        var again = row.getAttribute("data-choice") === choice;
        clear();
        if (again) { status.textContent = "Undone"; return; }
        row.setAttribute("data-choice", choice);
        row.classList.add("is-settled");
        button.setAttribute("aria-pressed", "true");
        if (choice === "take") fill.forEach(function (entry) { undo = undo.concat(applyOne(entry)); });
        status.textContent = TEXT[choice] + ". Nothing is saved until you press Save.";
      });
    });
  }

  document.querySelectorAll("[data-field-update]").forEach(setup);
})();
