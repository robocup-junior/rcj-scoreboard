/* The checklist editor (templates/inspection/_checklist_editor.html): rows are added, moved and
   removed in the browser; the form posts once, on Save. Position is each row's place in the table.
   Remove hides the row at once and ticks its hidden DELETE box, so Save deletes it and Cancel
   keeps it. */
(function () {
  var form = document.querySelector("[data-checklist-editor]");
  if (!form) return;
  var body = form.querySelector("[data-item-rows]");
  var total = form.querySelector('input[name="items-TOTAL_FORMS"]');
  var template = document.getElementById("item-row-template");

  function rows() {
    return Array.prototype.slice.call(body.querySelectorAll("[data-item-row]"));
  }
  function renumber() {
    rows().forEach(function (row, index) {
      row.querySelector('input[name$="-position"]').value = index;
    });
  }
  function neighbour(row, direction) {
    var next = direction < 0 ? row.previousElementSibling : row.nextElementSibling;
    while (next && next.hidden) {
      next = direction < 0 ? next.previousElementSibling : next.nextElementSibling;
    }
    return next;
  }

  form.addEventListener("click", function (event) {
    var button = event.target.closest("button");
    if (!button || !form.contains(button)) return;
    var row = button.closest("[data-item-row]");
    if (button.hasAttribute("data-add-item")) {
      var index = parseInt(total.value, 10);
      var holder = document.createElement("tbody");
      holder.innerHTML = template.innerHTML.replace(/__prefix__/g, index);
      var fresh = holder.querySelector("[data-item-row]");
      body.appendChild(fresh);
      total.value = index + 1;
      renumber();
      fresh.querySelector('input[name$="-label"]').focus();
    } else if (row && button.hasAttribute("data-move")) {
      var direction = parseInt(button.getAttribute("data-move"), 10);
      var sibling = neighbour(row, direction);
      if (!sibling) return;
      body.insertBefore(row, direction < 0 ? sibling : sibling.nextElementSibling);
      renumber();
      button.focus();
    } else if (row && button.hasAttribute("data-remove")) {
      row.querySelector('input[name$="-DELETE"]').checked = true;
      row.hidden = true;
    }
  });

  form.addEventListener("submit", renumber);
  rows().forEach(function (row) {
    row.hidden = row.querySelector('input[name$="-DELETE"]').checked;
  });
  renumber();
})();
