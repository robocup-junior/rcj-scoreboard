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

  // Another place under "Where" is another page: ask before typed changes are lost.
  var changed = false;
  ["input", "change"].forEach(function (name) {
    form.addEventListener(name, function (event) {
      if (event.target.closest("[data-todo-kind]")) changed = true;
    });
  });
  form.addEventListener("submit", function () {
    changed = false;
  });
  window.addEventListener("beforeunload", function (event) {
    if (changed) event.preventDefault();
  });
  apply();
  openTarget();
})();
