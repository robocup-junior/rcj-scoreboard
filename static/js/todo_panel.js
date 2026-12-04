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
  var list = filter && filter.querySelector("[data-picklist]"); // a single pick list
  var boxes = list ? Array.prototype.slice.call(list.querySelectorAll('input[type="radio"]')) : [];
  if (boxes.length > 2) {
    var fkey = "todo-filter:" + root.getAttribute("data-todo-tournament");
    function picked() {
      var box = list.querySelector('input[type="radio"]:checked');
      return box ? box.value : "";
    }
    function show(value) {
      root.querySelectorAll(".todo-league").forEach(function (section) {
        var wide = section.hasAttribute("data-todo-wide");
        section.hidden = !!value && !wide && section.getAttribute("data-todo-league") !== value;
      });
    }
    var saved = "";
    try { saved = window.localStorage.getItem(fkey) || ""; } catch (e) { /* private mode */ }
    if (boxes.some(function (b) { return b.value === saved; })) {
      if (list.picklist) list.picklist.set([saved]);
      else boxes.forEach(function (b) { b.checked = b.value === saved; });
    }
    filter.hidden = false;
    show(picked());
    list.addEventListener("change", function (e) {
      if (e.target.type !== "radio") return;
      show(picked());
      try { window.localStorage.setItem(fkey, picked()); } catch (e2) { /* private mode */ }
    });
  }
})();
