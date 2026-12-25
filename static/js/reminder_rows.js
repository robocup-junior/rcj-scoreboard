// The reminder rows of notifications/_reminder_rows.html ("15 minutes before") and
// _reminder_at_rows.html ("at 7 Nov 07:30"): "Add" appends a row, "Remove" drops one. Without JS the
// rows already on the page still post, and the server ignores a blank row.
// RCJReminderRows.fill(box, minutes, at) shows these rows in the two lists inside `box` in place of
// what they hold; RCJReminderRows.read(box) is what they hold, as the server takes it:
// [{before: minutes}, ..., {at: "2026-11-07T07:30"}, ...], without the blank ones.
(function () {
  "use strict";
  var MINUTES = { days: 1440, hours: 60, minutes: 1 };
  var seq = 0;

  // A row's unit is a pick list whose radios are named per row ("<name>__unit.<row>"): a new row
  // gets its own name and ids in place of the template's NEWROW.
  function addBefore(box) {
    var holder = document.createElement("ul");
    holder.innerHTML = box.querySelector("[data-reminder-template]").innerHTML.replace(/NEWROW/g, "n" + ++seq);
    var row = holder.querySelector("[data-reminder-row]");
    box.querySelector("[data-reminder-list]").appendChild(row);
    return row;
  }

  function addAt(box, value) {
    var input = rcj.el("input", {
      type: "datetime-local", class: "form-control form-control-sm d-inline-block", style: "width: 14rem", name: box.dataset.name,
    });
    input.value = value;
    box.querySelector("[data-once-list]").append(rcj.el("li", { class: "mb-1" }, input, " ",
      rcj.el("button", { type: "button", class: "btn btn-sm btn-outline-secondary", "data-once-remove": true }, "Remove")));
  }

  window.RCJReminderRows = {
    fill: function (box, minutes, at) {
      var before = box.querySelector("[data-reminder-rows]"), times = box.querySelector("[data-reminder-at-rows]");
      before.querySelector("[data-reminder-list]").replaceChildren();
      minutes.forEach(function (total) {
        var unit = Object.keys(MINUTES).find(function (name) { return total % MINUTES[name] === 0; });
        var row = addBefore(before);
        row.querySelector('input[type="number"]').value = total / MINUTES[unit];
        row.querySelectorAll('input[type="radio"]').forEach(function (radio) { radio.checked = radio.value === unit; });
        window.RCJPickList.init(row);
      });
      times.querySelector("[data-once-list]").replaceChildren();
      at.forEach(function (value) { addAt(times, value); });
    },
    read: function (box) {
      var before = Array.from(box.querySelectorAll("[data-reminder-row]"), function (row) {
        return { before: Math.round(row.querySelector('input[type="number"]').value * MINUTES[rcj.picked(row)]) };
      }).filter(function (row) { return row.before > 0; });
      var at = Array.from(box.querySelectorAll("[data-once-list] input"), function (input) { return { at: input.value }; });
      return before.concat(at.filter(function (row) { return row.at; }));
    },
  };

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-reminder-add], [data-once-add], [data-reminder-remove], [data-once-remove]");
    if (!button) return;
    if (button.matches("[data-reminder-add]")) window.RCJPickList.init(addBefore(button.closest("[data-reminder-rows]")));
    else if (button.matches("[data-once-add]")) addAt(button.closest("[data-reminder-at-rows]"), "");
    else button.closest("li").remove();
  });
})();
