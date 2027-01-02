// Reminder lists: "Add" appends a row from the template, "Remove" drops one. Without JS the
// rows already on the page still post, and a blank row is ignored by the server.
// A row's unit is a pick list whose radios are named per row ("<name>__unit.<row>"): a new row
// gets its own name and ids in place of the template's NEWROW. RCJReminderRows.append(box, unit)
// adds one (the unit picked) and returns it; RCJReminderRows.unit(row) reads a row's unit.
(function () {
  "use strict";
  var seq = 0;

  function append(box, unit) {
    var template = box.querySelector("[data-reminder-template]");
    var holder = document.createElement("ul");
    holder.innerHTML = template.innerHTML.replace(/NEWROW/g, "n" + ++seq);
    var row = holder.querySelector("[data-reminder-row]");
    box.querySelector("[data-reminder-list]").appendChild(row);
    if (unit) {
      row.querySelectorAll('input[type="radio"]').forEach(function (r) { r.checked = r.value === unit; });
    }
    if (window.RCJPickList) window.RCJPickList.init(row);
    return row;
  }

  function unit(row) {
    var box = row.querySelector('input[type="radio"]:checked');
    return box ? box.value : "";
  }

  window.RCJReminderRows = { append: append, unit: unit };

  document.addEventListener("click", function (event) {
    var add = event.target.closest("[data-reminder-add]");
    var remove = event.target.closest("[data-reminder-remove]");
    if (add) {
      append(add.closest("[data-reminder-rows]"));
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
    row.innerHTML = '<input type="datetime-local" class="form-control form-control-sm d-inline-block" style="width: 14rem" name="' + add.getAttribute("data-name") + '"> <button type="button" class="btn btn-sm btn-outline-secondary" data-once-remove></button>';
    row.querySelector("button").textContent = pgettext("button", "Remove");
    list.appendChild(row);
  });
  document.addEventListener("click", function (event) {
    var remove = event.target.closest("[data-once-remove]");
    if (remove) remove.closest("li").remove();
  });
})();
