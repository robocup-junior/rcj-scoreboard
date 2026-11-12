// Collapse a league's to-do list on the dashboard; remembered per user and tournament
// in this browser (localStorage), so no server round trip is needed (#386).
(function () {
  var root = document.getElementById("todo-dashboard");
  if (!root) return;
  var prefix = "todo-collapsed:" + root.getAttribute("data-todo-tournament") + ":";
  function read(key) {
    try { return window.localStorage.getItem(prefix + key) === "1"; } catch (e) { return false; }
  }
  function write(key, collapsed) {
    try { window.localStorage.setItem(prefix + key, collapsed ? "1" : "0"); } catch (e) { /* private mode */ }
  }
  root.querySelectorAll(".todo-league").forEach(function (section) {
    var key = section.getAttribute("data-todo-league");
    var button = section.querySelector(".todo-toggle");
    function apply(collapsed) {
      section.classList.toggle("todo-collapsed", collapsed);
      button.setAttribute("aria-expanded", collapsed ? "false" : "true");
    }
    apply(read(key));
    button.addEventListener("click", function () {
      var collapsed = !section.classList.contains("todo-collapsed");
      apply(collapsed);
      write(key, collapsed);
    });
  });
  // League filter: show one league's list (the tournament-wide list stays); remembered like the folds.
  var filter = root.querySelector("[data-todo-filter]");
  var select = root.querySelector("[data-todo-filter-select]");
  if (filter && select && select.options.length > 2) {
    var fkey = "todo-filter:" + root.getAttribute("data-todo-tournament");
    function show(value) {
      root.querySelectorAll(".todo-league").forEach(function (section) {
        var wide = section.hasAttribute("data-todo-wide");
        section.hidden = !!value && !wide && section.getAttribute("data-todo-league") !== value;
      });
    }
    var saved = "";
    try { saved = window.localStorage.getItem(fkey) || ""; } catch (e) { /* private mode */ }
    if (Array.prototype.some.call(select.options, function (o) { return o.value === saved; })) select.value = saved;
    filter.hidden = false;
    show(select.value);
    select.addEventListener("change", function () {
      show(select.value);
      try { window.localStorage.setItem(fkey, select.value); } catch (e) { /* private mode */ }
    });
  }
})();
