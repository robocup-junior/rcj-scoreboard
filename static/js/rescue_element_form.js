/* The element type form: the values a link fixes appear for the chosen input, typing icon
 * characters picks "Characters", choosing an icon file picks "Upload a file", the colour picker
 * picks "Other colour", the group's text box shows when "New group..." is picked, and the hand
 * fields are a list of rows (add, remove) kept in one hidden JSON input the server reads. */
(function () {
  "use strict";
  var form = document.querySelector("[data-element-form]");
  if (!form) return;

  // --- link values: only the chosen input's groups show ---------------------------------------
  function showLinkValues() {
    var picked = form.querySelector('input[name="link_input"]:checked');
    var value = picked ? picked.value : "";
    form.querySelectorAll("[data-link-values]").forEach(function (box) {
      box.hidden = box.getAttribute("data-link-values") !== value;
    });
  }
  form.addEventListener("change", function (e) {
    if (e.target.name === "link_input") showLinkValues();
  });
  showLinkValues();

  // --- a typed or chosen value picks the radio that names it ----------------------------------
  function picks(selector, radioName, value, when) {
    var input = form.querySelector(selector);
    if (!input) return;
    input.addEventListener(when, function () {
      var radio = form.querySelector('input[name="' + radioName + '"][value="' + value + '"]');
      if (radio && input.value) radio.checked = true;
    });
  }
  picks('input[name="icon_text"]', "icon", "text", "input");
  picks('input[name="icon_file"]', "icon", "upload", "change");
  picks('input[name="colour_custom"]', "colour", "custom", "input");

  // --- "New group..." shows the text box for the new name ---------------------------------------
  var newGroup = form.querySelector("[data-group-new]");
  function showNewGroup() {
    var picked = form.querySelector('input[name="group"]:checked');
    if (newGroup) newGroup.hidden = !picked || picked.value !== "__new__";
  }
  form.addEventListener("change", function (e) {
    if (e.target.name === "group") showNewGroup();
  });
  showNewGroup();

  // --- hand fields -----------------------------------------------------------------------------
  var holder = form.querySelector("[data-fields-editor]");
  var store = form.querySelector('input[name="fields_json"]');
  if (!holder || !store) return;
  var KINDS = [["text", "Text"], ["number", "Number"], ["tick", "Yes / no"], ["choice", "Choice"]];
  var known = KINDS.map(function (k) { return k[0]; });
  var fields;
  try { fields = JSON.parse(store.value || "[]"); } catch (e) { fields = []; }

  function save() { store.value = JSON.stringify(fields); }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") node.textContent = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { node.appendChild(c); });
    return node;
  }

  function row(field, n) {
    var box = el("div", { class: "border rounded p-2 mb-2", "data-field-row": "" });
    if (known.indexOf(field.kind) < 0) {
      box.appendChild(el("span", { text: (field.label || field.key) + " (a kind of field this site does not edit)", class: "me-3" }));
    } else {
      var label = el("input", { type: "text", class: "form-control", maxlength: "200", "aria-label": "Field " + (n + 1) + " name", placeholder: "Name of the field" });
      label.value = field.label || "";
      label.addEventListener("input", function () { field.label = label.value; save(); });
      box.appendChild(el("div", { class: "mb-2" }, [label]));
      var group = el("div", { class: "btn-group btn-group-sm mb-2", role: "group", "aria-label": "Kind of field " + (n + 1) });
      KINDS.forEach(function (k) {
        var b = el("button", { type: "button", class: "btn btn-outline-secondary" + (field.kind === k[0] ? " active" : ""), "aria-pressed": String(field.kind === k[0]), text: k[1] });
        b.addEventListener("click", function () {
          field.kind = k[0];
          if (k[0] === "choice" && !field.options) field.options = [];
          save(); render();
        });
        group.appendChild(b);
      });
      box.appendChild(group);
      if (field.kind === "choice") {
        var opts = el("textarea", { class: "form-control mb-2", rows: "3", "aria-label": "Options of field " + (n + 1), placeholder: "One option per line" });
        opts.value = (field.options || []).join("\n");
        opts.addEventListener("input", function () {
          field.options = opts.value.split("\n").map(function (s) { return s.trim(); }).filter(Boolean);
          save();
        });
        box.appendChild(opts);
      }
      var tick = el("input", { type: "checkbox", class: "form-check-input", id: "field-show-" + n });
      tick.checked = !!field.show_on_map;
      tick.addEventListener("change", function () { field.show_on_map = tick.checked; save(); });
      box.appendChild(el("div", { class: "form-check d-inline-block me-3" }, [tick, el("label", { class: "form-check-label", for: "field-show-" + n, text: "Show on the map" })]));
    }
    var remove = el("button", { type: "button", class: "btn btn-sm btn-outline-danger", text: "Remove" });
    remove.addEventListener("click", function () { fields.splice(n, 1); save(); render(); });
    box.appendChild(remove);
    return box;
  }

  function render() {
    holder.textContent = "";
    fields.forEach(function (f, n) { holder.appendChild(row(f, n)); });
    if (!fields.length) holder.appendChild(el("p", { class: "muted", text: "No hand fields." }));
  }

  var add = form.querySelector("[data-add-field]");
  if (add) add.addEventListener("click", function () {
    fields.push({ label: "", kind: "text", show_on_map: false });
    save(); render();
    var inputs = holder.querySelectorAll('input[type="text"]');
    if (inputs.length) inputs[inputs.length - 1].focus();
  });
  render();
})();
