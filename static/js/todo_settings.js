// To-do settings (templates/todo/_settings_form.html): a search and "Changed from the default"
// hide the lines that do not match, and a link to one line ("When does this appear?") opens its
// group; leaving with unsaved changes asks first. On the client, because a swapped page would lose what is typed in the lines. Without
// JS the groups open and close by themselves and the filter stays hidden.
(function () {
  "use strict";

  var form = document.querySelector("[data-todo-settings]");
  if (!form) return;
  var bar = form.querySelector("[data-todo-set-filter]");
  var search = document.getElementById("todo-set-q");
  var own = document.getElementById("todo-set-own");
  var count = form.querySelector("[data-todo-set-count]");
  var none = form.querySelector("[data-todo-set-none]");
  var groups = Array.prototype.slice.call(form.querySelectorAll("[data-todo-set-group]"));
  var filtering = false;
  bar.hidden = false;

  function apply() {
    var words = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    var active = words.length > 0 || own.checked;
    var total = 0;
    var shown = 0;
    groups.forEach(function (group) {
      var visible = 0;
      group.querySelectorAll("[data-todo-kind]").forEach(function (row) {
        var match =
          (!own.checked || row.hasAttribute("data-own")) &&
          words.every(function (word) {
            return row.getAttribute("data-search").indexOf(word) !== -1;
          });
        row.hidden = !match;
        total += 1;
        if (match) visible += 1;
      });
      shown += visible;
      group.hidden = visible === 0;
      // The groups open while a filter is on, and go back to how they were after it.
      if (active && !filtering) group.dataset.wasOpen = group.open ? "1" : "";
      if (active) group.open = visible > 0;
      else if (filtering) group.open = group.dataset.wasOpen === "1";
    });
    filtering = active;
    none.hidden = shown !== 0;
    count.textContent = shown === total ? total + " to-dos" : shown + " of " + total + " to-dos";
  }

  function openTarget() {
    var row = location.hash && document.getElementById(location.hash.slice(1));
    var group = row && row.closest("[data-todo-set-group]");
    if (!group) return;
    group.open = true;
    row.scrollIntoView({ block: "center" });
    row.classList.add("todo-set-target");
    var field = row.querySelector("input:not([type=hidden])");
    if (field) field.focus({ preventScroll: true });
  }

  search.addEventListener("input", apply);
  own.addEventListener("change", apply);
  search.addEventListener("keydown", function (event) {
    // Enter would save the page; the list is already filtered.
    if (event.key === "Enter") event.preventDefault();
  });
  window.addEventListener("hashchange", openTarget);

  // --- Changes: a line that differs from the page's saved state is marked, the bar at the bottom
  // counts them, and "Use the default" fills in the default without saving.

  var rows = Array.prototype.slice.call(form.querySelectorAll("[data-todo-kind]"));
  var save = form.querySelector("[data-todo-set-save]");
  var undo = form.querySelector("[data-todo-set-undo]");
  var unsaved = form.querySelector("[data-todo-set-unsaved]");

  function inputs(row, prefix) {
    var step = row.getAttribute("data-todo-kind");
    return Array.prototype.slice.call(form.querySelectorAll('[name="' + prefix + "_" + step + '"]'));
  }

  function read(row) {
    var values = {};
    ["on", "n", "u", "w", "x"].forEach(function (prefix) {
      var found = inputs(row, prefix);
      if (!found.length) return;
      if (prefix === "on") values.on = found[0].checked;
      else if (found[0].type === "radio") {
        var picked = found.filter(function (radio) { return radio.checked; })[0];
        values[prefix] = picked ? picked.value : "";
      } else values[prefix] = found[0].value;
    });
    return values;
  }

  function write(row, values) {
    Object.keys(values).forEach(function (prefix) {
      inputs(row, prefix).forEach(function (input) {
        if (prefix === "on") input.checked = values.on;
        else if (input.type === "radio") {
          if (input.value !== values[prefix] || input.checked) return;
          input.checked = true;
          input.dispatchEvent(new Event("change", { bubbles: true }));
        } else input.value = values[prefix];
      });
    });
    refresh(row);
  }

  function same(row, one, other) {
    return Object.keys(one).every(function (key) {
      // Without a number, what is left in its field does not count.
      if (key === "n" && one.u === "asap" && other.u === "asap") return true;
      return String(one[key]) === String(other[key]);
    });
  }

  function refresh(row) {
    var now = read(row);
    var saved = JSON.parse(row.dataset.saved);
    var dirty = !same(row, now, saved);
    row.toggleAttribute("data-dirty", dirty);
    row.classList.toggle("todo-set-off", now.on === false);
    var asap = now.u === "asap";
    row.classList.toggle("todo-set-asap", asap);
    row.querySelectorAll("[data-todo-set-number], [data-todo-set-about]").forEach(function (part) {
      part.hidden = asap;
    });
    var standard = same(row, now, JSON.parse(row.getAttribute("data-reset")));
    row.toggleAttribute("data-own", !standard);
    row.querySelector("[data-todo-set-changed]").hidden = standard;
    var count = form.querySelectorAll("[data-todo-kind][data-dirty]").length;
    save.toggleAttribute("data-dirty", count > 0);
    undo.hidden = count === 0;
    unsaved.textContent = count ? count + " unsaved change" + (count === 1 ? "" : "s") : "";
  }

  rows.forEach(function (row) {
    row.dataset.saved = JSON.stringify(read(row));
    row.addEventListener("input", function () { refresh(row); });
    row.addEventListener("change", function () { refresh(row); });
    row.querySelector("[name=reset]").addEventListener("click", function (event) {
      event.preventDefault();
      write(row, JSON.parse(row.getAttribute("data-reset")));
    });
    refresh(row);
  });
  undo.addEventListener("click", function () {
    form.querySelectorAll("[data-todo-kind][data-dirty]").forEach(function (row) {
      write(row, JSON.parse(row.dataset.saved));
    });
  });

  // Another place under "Where" is another page, too: ask before typed changes are lost.
  var leaving = false;
  form.addEventListener("submit", function () { leaving = true; });
  window.addEventListener("beforeunload", function (event) {
    if (!leaving && save.hasAttribute("data-dirty")) event.preventDefault();
  });
  apply();
  openTarget();
})();
