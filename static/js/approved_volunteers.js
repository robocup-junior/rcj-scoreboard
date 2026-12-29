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

  function toast(message, level) {
    if (message && window.rcjToast) window.rcjToast(message, { level: level });
  }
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
    fetch(form.getAttribute("action"), {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    })
      .then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          if (!response.ok || !data.ok) throw new Error(data.message || gettext("Save failed. Reload the page and try again."));
          return data;
        });
      })
      .then(function (data) { saved.set(form, sent); toast(data.message, "success"); })
      .catch(function (error) {
        boxes(form).forEach(function (b, i) { b.checked = saved.get(form)[i]; });
        toast(error instanceof TypeError ? gettext("Save failed. Check the connection and try again.") : error.message, "error");
      })
      .finally(function () { row.classList.remove("row-saving"); });
  }

  root.addEventListener("change", function (event) {
    var box = event.target;
    if (box.type !== "checkbox" || !box.form || !saved.has(box.form)) return;
    if (!box.checked) {
      // The role stays ticked until the person says yes (an in-page question, never a browser pop-up).
      box.checked = true;
      var names = { role: box.dataset.roleLabel, person: box.dataset.person };
      window.rcjConfirm(interpolate(gettext("Take %(role)s away from %(person)s?"), names, true), function () {
        box.checked = false;
        save(box.form);
      }, interpolate(gettext("Take %(role)s away"), names, true), { danger: true, anchor: box });
      return;
    }
    save(box.form);
  });

  root.querySelectorAll("[data-autosave-fallback]").forEach(function (n) { n.hidden = true; });
  var note = root.querySelector("[data-approved-note]");
  if (note) note.hidden = false;
})();
