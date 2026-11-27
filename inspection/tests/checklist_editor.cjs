// Runs the shipped static/js/checklist_editor.js against fakes: adding a row, removing a saved
// and a new one, and moving rows, for the item list and for the photo slot list (the same editor
// with its own row and Add attributes). Prints the observations as JSON.
const path = require('node:path');
const {createEditor} = require(path.resolve(__dirname, '../../static/js/checklist_editor.js'));

function fakeRow(index, pk) {
  const row = {
    hidden: false,
    parent: null,
    fields: {
      pk: {value: pk || ''},
      position: {value: index},
      DELETE: {checked: false},
      label: {value: 'item ' + index},
    },
    querySelector(sel) { return this.fields[/-(\w+)"\]/.exec(sel)[1]]; },
    closest() { return this; },
    remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); },
    get previousElementSibling() { return this.parent.children[this.parent.children.indexOf(this) - 1] || null; },
    get nextElementSibling() { return this.parent.children[this.parent.children.indexOf(this) + 1] || null; },
  };
  return row;
}

function fakeBody(rows) {
  const body = {
    children: rows,
    querySelectorAll() { return this.children.slice(); },
    contains(row) { return row.parent === this; },
    appendChild(row) { row.parent = this; this.children.push(row); },
    insertBefore(row, ref) {
      this.children.splice(this.children.indexOf(row), 1);
      const at = ref ? this.children.indexOf(ref) : this.children.length;
      this.children.splice(at, 0, row);
    },
  };
  rows.forEach(r => { r.parent = body; });
  return body;
}

const button = (attr, row, value) => ({
  closest: () => row || null,
  hasAttribute: name => name === attr,
  getAttribute: () => value,
});

function setup() {
  const saved = [fakeRow(0, '11'), fakeRow(1, '12'), fakeRow(2, '13')];
  const body = fakeBody(saved.slice());
  const total = {value: '3'};
  let focused = null;
  const editor = createEditor({
    body, total,
    makeRow: index => fakeRow(index, ''),
    focus: row => { focused = row; },
  });
  editor.start();
  return {saved, body, total, editor, focused: () => focused};
}

const labels = body => body.children.map(r => r.fields.label.value);
const positions = body => body.children.map(r => r.fields.position.value);
const out = {};

{
  const s = setup();
  s.editor.click(button('data-add-item'));
  const fresh = s.body.children[3];
  out.add = {rows: s.body.children.length, total: s.total.value, label: fresh.fields.label.value,
    position: fresh.fields.position.value, focused: s.focused() === fresh};
  s.editor.click(button('data-add-item'));
  out.add.nextTotal = s.total.value;
}
{
  const s = setup();
  s.editor.click(button('data-remove', s.saved[1]));
  out.removeSaved = {hidden: s.saved[1].hidden, delete: s.saved[1].fields.DELETE.checked,
    stillThere: s.body.children.length, total: s.total.value};
}
{
  const s = setup();
  s.editor.click(button('data-add-item'));
  s.editor.click(button('data-remove', s.body.children[3]));
  const fresh = s.body.children[3];
  out.removeNew = {rows: s.body.children.length, total: s.total.value, hidden: fresh.hidden,
    delete: fresh.fields.DELETE.checked};
}
{
  const s = setup();
  s.editor.click(button('data-move', s.saved[1], '-1'));
  out.up = {labels: labels(s.body), positions: positions(s.body)};
  s.editor.click(button('data-move', s.saved[1], '1'));
  s.editor.click(button('data-move', s.saved[1], '1'));
  out.down = {labels: labels(s.body), positions: positions(s.body)};
  s.editor.click(button('data-move', s.saved[1], '1'));
  out.lastStays = labels(s.body);
}
{
  const s = setup();
  s.editor.click(button('data-remove', s.saved[1]));
  s.editor.click(button('data-move', s.saved[0], '1'));
  out.skipsHidden = labels(s.body);
}
{
  // The photo slot list: its own row and Add attributes, its own form count.
  const slots = [fakeRow(0, 'top'), fakeRow(1, 'front'), fakeRow(2, 'bottom')];
  const body = fakeBody(slots.slice());
  const total = {value: '3'};
  const editor = createEditor({
    body, total, rowAttr: 'data-slot-row', addAttr: 'data-add-slot',
    makeRow: index => fakeRow(index, ''),
    focus: () => {},
  });
  editor.start();
  editor.click(button('data-add-slot'));
  out.slotAdd = {rows: body.children.length, total: total.value, position: body.children[3].fields.position.value};
  editor.click(button('data-move', slots[2], '-1'));
  out.slotMove = {labels: labels(body), positions: positions(body)};
  editor.click(button('data-remove', slots[0]));
  out.slotRemove = {hidden: slots[0].hidden, delete: slots[0].fields.DELETE.checked, total: total.value};
  // An Add button of the item list is not this list's; a button in a slot row is.
  const inItems = button('data-move', fakeRow(0, '99'), '1');
  out.owns = {
    addSlot: editor.owns(button('data-add-slot')),
    addItem: editor.owns(button('data-add-item')),
    slotRowButton: editor.owns(button('data-move', slots[1], '1')),
    itemRowButton: editor.owns(inItems),
  };
}
console.log(JSON.stringify(out));
