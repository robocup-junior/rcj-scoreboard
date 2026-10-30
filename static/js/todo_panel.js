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
})();
