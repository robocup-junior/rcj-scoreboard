/* The checklist editor (templates/inspection/_checklist_editor.html): rows are added, moved and
   removed in the browser; the form posts once, on Save. Position is each row's place in the table.
   Remove hides a saved row at once and ticks its hidden DELETE box, so Save deletes it and Cancel
   keeps it; a row that was only just added is dropped. The logic takes its elements as
   arguments so that inspection/tests/checklist_editor.cjs can run it against fakes. */
(function (root) {
  function createEditor(deps) {
    var body = deps.body;
    var total = deps.total;

    function rows() {
      return Array.prototype.slice.call(body.querySelectorAll("[data-item-row]"));
    }
    function field(row, name) {
      return row.querySelector('input[name$="-' + name + '"]');
    }
    function renumber() {
      rows().forEach(function (row, index) {
        field(row, "position").value = index;
      });
    }
    function neighbour(row, direction) {
      var next = direction < 0 ? row.previousElementSibling : row.nextElementSibling;
      while (next && next.hidden) {
        next = direction < 0 ? next.previousElementSibling : next.nextElementSibling;
      }
      return next;
    }

    function click(button) {
      var row = button.closest("[data-item-row]");
      if (button.hasAttribute("data-add-item")) {
        var index = parseInt(total.value, 10);
        var fresh = deps.makeRow(index);
        body.appendChild(fresh);
        total.value = String(index + 1);
        renumber();
        deps.focus(fresh);
      } else if (row && button.hasAttribute("data-move")) {
        var direction = parseInt(button.getAttribute("data-move"), 10);
        var sibling = neighbour(row, direction);
        if (!sibling) return;
        body.insertBefore(row, direction < 0 ? sibling : sibling.nextElementSibling);
        renumber();
      } else if (row && button.hasAttribute("data-remove")) {
        // Hidden, not dropped: the form indexes stay dense and Save skips a removed new row.
        field(row, "DELETE").checked = true;
        row.hidden = true;
        renumber();
      }
    }

    function start() {
      rows().forEach(function (row) {
        row.hidden = field(row, "DELETE").checked;
      });
      renumber();
    }

    return {click: click, submit: renumber, start: start};
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {createEditor: createEditor};
    return;
  }

  var form = root.document && root.document.querySelector("[data-checklist-editor]");
  if (!form) return;
  var template = root.document.getElementById("item-row-template");
  var editor = createEditor({
    body: form.querySelector("[data-item-rows]"),
    total: form.querySelector('input[name="items-TOTAL_FORMS"]'),
    makeRow: function (index) {
      var holder = root.document.createElement("tbody");
      holder.innerHTML = template.innerHTML.replace(/__prefix__/g, index);
      return holder.querySelector("[data-item-row]");
    },
    focus: function (row) {
      row.querySelector('input[name$="-label"]').focus();
    },
  });
  form.addEventListener("click", function (event) {
    var button = event.target.closest("button");
    if (button && form.contains(button)) editor.click(button);
  });
  form.addEventListener("submit", editor.submit);
  editor.start();
})(typeof window !== "undefined" ? window : this);
