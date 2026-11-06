// Reminder lists: "Add" appends a row from the template, "Remove" drops one. Without JS the
// rows already on the page still post, and a blank row is ignored by the server.
(function () {
  "use strict";
  document.addEventListener("click", function (event) {
    var add = event.target.closest("[data-reminder-add]");
    var remove = event.target.closest("[data-reminder-remove]");
    if (add) {
      var box = add.closest("[data-reminder-rows]");
      var template = box.querySelector("[data-reminder-template]");
      box.querySelector("[data-reminder-list]").appendChild(template.content.cloneNode(true));
    } else if (remove) {
      remove.closest("[data-reminder-row]").remove();
    }
  });
  document.addEventListener("click", function (event) {
    var add = event.target.closest("[data-once-add]");
    if (!add) return;
    var list = add.parentElement.querySelector("[data-once-list]");
    var row = document.createElement("li");
    row.className = "mb-1";
    row.innerHTML = '<input type="datetime-local" class="form-control form-control-sm d-inline-block" style="width: 14rem" name="' + add.getAttribute("data-name") + '"> <button type="button" class="btn btn-sm btn-outline-secondary" data-once-remove>Remove</button>';
    list.appendChild(row);
  });
  document.addEventListener("click", function (event) {
    var remove = event.target.closest("[data-once-remove]");
    if (remove) remove.closest("li").remove();
  });
})();
