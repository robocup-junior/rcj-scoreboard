/* The checklist editor (templates/inspection/_checklist_editor.html): the photo slots and the item
   rows are added, moved and removed in the browser; the form posts once, on Save. Position is each
   row's place in its table. Remove hides a saved row at once and ticks its hidden DELETE box, so
   Save deletes it and Cancel keeps it; a row that was only just added is dropped. One editor
   handles one list (rowAttr marks its rows, addAttr its Add button); the page runs one for the
   slots and one for the items. The logic takes its elements as arguments so that
   inspection/tests/checklist_editor.cjs can run it against fakes. */
(function (root) {
  function createEditor(deps) {
    var body = deps.body;
    var total = deps.total;
    var rowAttr = deps.rowAttr || "data-item-row";
    var addAttr = deps.addAttr || "data-add-item";

    function rows() {
      return Array.prototype.slice.call(body.querySelectorAll("[" + rowAttr + "]"));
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

    /** Whether the button belongs to this list: its Add button or a button inside one of its rows. */
    function owns(button) {
      if (button.hasAttribute(addAttr)) return true;
      var row = button.closest("[" + rowAttr + "]");
      return Boolean(row) && body.contains(row);
    }

    function click(button) {
      var row = button.closest("[" + rowAttr + "]");
      if (button.hasAttribute(addAttr)) {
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

    return {click: click, owns: owns, submit: renumber, start: start};
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {createEditor: createEditor};
    return;
  }

  var form = root.document && root.document.querySelector("[data-checklist-editor]");
  if (!form) return;

  function listEditor(rowsSelector, totalName, templateId, rowAttr, addAttr) {
    var body = form.querySelector(rowsSelector);
    var template = root.document.getElementById(templateId);
    return createEditor({
      body: body,
      total: form.querySelector('input[name="' + totalName + '"]'),
      rowAttr: rowAttr,
      addAttr: addAttr,
      makeRow: function (index) {
        var holder = root.document.createElement("tbody");
        holder.innerHTML = template.innerHTML.replace(/__prefix__/g, index);
        var row = holder.querySelector("[" + rowAttr + "]");
        if (root.RCJPickList) root.RCJPickList.init(row); // the row's Kind pick list
        return row;
      },
      focus: function (row) {
        row.querySelector('input[name$="-label"]').focus();
      },
    });
  }

  var editors = [
    listEditor("[data-slot-rows]", "slots-TOTAL_FORMS", "slot-row-template", "data-slot-row", "data-add-slot"),
    listEditor("[data-item-rows]", "items-TOTAL_FORMS", "item-row-template", "data-item-row", "data-add-item"),
  ];
  form.addEventListener("click", function (event) {
    var button = event.target.closest("button");
    if (!button || !form.contains(button)) return;
    editors.forEach(function (editor) {
      if (editor.owns(button)) editor.click(button);
    });
  });
  form.addEventListener("submit", function () {
    editors.forEach(function (editor) { editor.submit(); });
  });
  editors.forEach(function (editor) { editor.start(); });
})(typeof window !== "undefined" ? window : this);
