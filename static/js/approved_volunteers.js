// "Approved volunteers" on the dashboard: search, and ticks that save as you click. Taking a role
// away asks first (the confirmation names the person and the role); a refused save puts the row
// back. Without JS each row's Save button posts the same form.
(function () {
  "use strict";

  var root = document.querySelector("[data-approved-volunteers]");
  if (!root) return;
  var rows = Array.prototype.slice.call(root.querySelectorAll("[data-approved-row]"));

  var search = root.querySelector("[data-approved-search]");
  search.addEventListener("input", function () {
    var q = search.value.trim().toLowerCase();
    rows.forEach(function (row) { row.hidden = q !== "" && row.dataset.search.indexOf(q) === -1; });
  });

  function boxes(form) {
    return Array.prototype.filter.call(form.elements, function (el) { return el.type === "checkbox"; });
  }
  var saved = new Map();
  rows.forEach(function (row) {
    var form = row.querySelector("form");
    saved.set(form, boxes(form).map(function (b) { return b.checked; }));
  });

  function save(form) {
    var sent = boxes(form).map(function (b) { return b.checked; });
    var row = form.closest("tr");
    row.classList.add("row-saving");
    rcj.api.post(form.getAttribute("action"), new FormData(form)).then(function (answer) {
      row.classList.remove("row-saving");
      if (answer.ok) {
        saved.set(form, sent);
        rcj.toast(answer.message, { level: "success" });
        return;
      }
      boxes(form).forEach(function (b, i) { b.checked = saved.get(form)[i]; });
      rcj.toast(!answer.status ? "Save failed. Check the connection and try again."
        : answer.body.message || "Save failed. Reload the page and try again.", { level: "error" });
    });
  }

  root.addEventListener("change", function (event) {
    var box = event.target;
    if (box.type !== "checkbox" || !box.form || !saved.has(box.form)) return;
    if (!box.checked) {
      // The role stays ticked until the person says yes (an in-page question, never a browser pop-up).
      box.checked = true;
      rcj.dialog.confirm({
        body: "Take " + box.dataset.roleLabel + " away from " + box.dataset.person + "?",
        action: "Take " + box.dataset.roleLabel + " away", danger: true, anchor: box,
      }).then(function (yes) {
        if (!yes) return;
        box.checked = false;
        save(box.form);
      });
      return;
    }
    save(box.form);
  });

  root.querySelectorAll("[data-autosave-fallback]").forEach(function (n) { n.hidden = true; });
  var note = root.querySelector("[data-approved-note]");
  if (note) note.hidden = false;
})();
