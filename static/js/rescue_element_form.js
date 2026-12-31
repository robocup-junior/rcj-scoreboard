/* The element type form: the values a link fixes (and the cognitive target rings) appear for the
 * chosen input, typing icon characters or choosing an icon file picks that icon (the file box opens
 * from "Upload SVG or PNG..."; "No icon" clears both), the colour picker is the last swatch and
 * picks itself, an effect or role that is valid on some placements only (data-placements, drawn from
 * the scope registries of rescue/elements/schema.py) is off with its reason while the placement says
 * otherwise, a live preview draws the type on an example tile after its placement, colour and icon,
 * the group's text box shows when "New group..." is picked, and the hand fields are a list of rows
 * (add, remove) kept in one hidden JSON input the server reads. */
(function () {
  "use strict";

  var KINDS = [["text", gettext("Text")], ["number", gettext("Number")], ["tick", gettext("Yes / no")], ["choice", gettext("Choice")]];
  var KNOWN_KINDS = KINDS.map(function (k) { return k[0]; });

  // Shared hand-fields editor used by element_type_edit.html and the public builder's "New type".
  window.RCJRescueFields = {
    mount: function (opts) {
      var el = window.rcj.el;
      var holder = opts.holder;
      var fields = opts.fields;
      var onChange = opts.onChange || function () {};
      var rowAttr = opts.rowAttr || "data-field-row";
      var idPrefix = opts.idPrefix || "field-show-";
      var inputClass = opts.inputClass || "form-control";
      var removeClass = opts.removeClass || "btn btn-sm btn-outline-danger";
      var showKey = opts.showKey || "show_on_map";
      var optsAsArray = opts.optionsAsArray !== false;

      function row(field, n) {
        var boxAttrs = { class: "border rounded p-2 mb-2" };
        boxAttrs[rowAttr] = "";
        var box = el("div", boxAttrs);
        if (KNOWN_KINDS.indexOf(field.kind) < 0) {
          box.appendChild(el("span", { text: (field.label || field.key) + " (a kind of field this site does not edit)", class: "me-3" }));
        } else {
          var label = el("input", {
            type: "text", class: inputClass, maxlength: "200",
            "aria-label": interpolate(gettext("Name of field %(number)s"), { number: n + 1 }, true),
            placeholder: gettext("Name of the field"),
          });
          label.value = field.label || "";
          label.addEventListener("input", function () { field.label = label.value; onChange(); });
          box.appendChild(el("div", { class: "mb-2" }, label));

          var group = el("div", { class: "btn-group btn-group-sm mb-2", role: "group", "aria-label": interpolate(gettext("Kind of field %(number)s"), { number: n + 1 }, true) });
          KINDS.forEach(function (k) {
            var b = el("button", {
              type: "button",
              class: "btn btn-outline-secondary" + (field.kind === k[0] ? " active" : ""),
              "aria-pressed": String(field.kind === k[0]),
              text: k[1],
            });
            b.addEventListener("click", function () {
              field.kind = k[0];
              if (k[0] === "choice" && field.options == null) field.options = optsAsArray ? [] : "";
              onChange(); render();
            });
            group.appendChild(b);
          });
          box.appendChild(group);

          if (field.kind === "choice") {
            var ta = el("textarea", {
              class: inputClass + " mb-2", rows: "3",
              "aria-label": interpolate(gettext("Options of field %(number)s"), { number: n + 1 }, true),
              placeholder: gettext("One option per line"),
            });
            ta.value = optsAsArray ? (field.options || []).join("\n") : (field.options || "");
            ta.addEventListener("input", function () {
              field.options = optsAsArray
                ? ta.value.split("\n").map(function (s) { return s.trim(); }).filter(Boolean)
                : ta.value;
              onChange();
            });
            box.appendChild(ta);
          }

          var tick = el("input", { type: "checkbox", class: "form-check-input", id: idPrefix + n });
          tick.checked = !!field[showKey];
          tick.addEventListener("change", function () { field[showKey] = tick.checked; onChange(); });
          box.appendChild(el("div", { class: "form-check d-inline-block me-3" },
            tick, el("label", { class: "form-check-label", for: idPrefix + n, text: gettext("Show on the map") })));
        }
        var remove = el("button", { type: "button", class: removeClass, text: gettext("Remove") });
        remove.addEventListener("click", function () { fields.splice(n, 1); onChange(); render(); });
        box.appendChild(remove);
        return box;
      }

      function render() {
        holder.textContent = "";
        fields.forEach(function (f, n) { holder.appendChild(row(f, n)); });
        if (!fields.length && opts.emptyText) {
          holder.appendChild(el("div", { class: "form-text mb-2", text: opts.emptyText }));
        }
      }

      if (opts.addButton) {
        opts.addButton.addEventListener("click", function () {
          var fresh = { label: "", kind: "text" };
          fresh[showKey] = false;
          if (!optsAsArray) fresh.options = "";
          fields.push(fresh);
          onChange(); render();
          var inputs = holder.querySelectorAll('input[type="text"]');
          if (inputs.length) inputs[inputs.length - 1].focus();
        });
      }
      render();
      return {
        render: render,
        reset: function () { fields.length = 0; render(); },
      };
    },
  };

  var form = document.querySelector("[data-element-form]");
  if (!form) return;

  // --- link values: only the chosen input's groups show ---------------------------------------
  function showLinkValues() {
    var picked = form.querySelector('input[name="link_input"]:checked');
    var value = picked ? picked.value : "";
    var any = false;
    form.querySelectorAll("[data-link-values]").forEach(function (box) {
      var is = box.getAttribute("data-link-values") === value;
      box.hidden = !is;
      any = any || is;
    });
    // the rings are the state of a linked input that has fields to fix
    var rings = form.querySelector("[data-link-rings]");
    if (rings) rings.hidden = !any;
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

  // --- the icon and the colour preview ----------------------------------------------------------
  var fileInput = form.querySelector('input[name="icon_file"]');
  var textInput = form.querySelector('input[name="icon_text"]');
  var nameInput = form.querySelector('input[name="name"]');
  var uploadButton = form.querySelector("[data-icon-upload]");
  var fileName = form.querySelector("[data-icon-file-name]");
  var preview = form.querySelector("[data-colour-preview]");
  var fileUrl = null;

  function chosen(name) {
    var radio = form.querySelector('input[name="' + name + '"]:checked');
    return radio ? radio.value : "";
  }

  // The icon now chosen as {kind: "svg" | "png" | "text" | "url", value}, or null for none.
  function currentIcon() {
    var choice = chosen("icon");
    if (choice === "text") return textInput.value ? { kind: "text", value: textInput.value } : null;
    if (choice === "upload") return fileUrl ? { kind: "url", value: fileUrl } : null;
    var radio = form.querySelector('input[name="icon"]:checked');
    return radio && radio.dataset.icon ? JSON.parse(radio.dataset.icon) : null;
  }

  // An <img> src for an icon: a file or png as it is, an svg with its currentColor painted `ink`.
  // An image never runs script, so whatever the file holds is drawn without being read here.
  function imageSrc(icon, ink) {
    if (icon.kind === "url" || icon.kind === "png") return icon.value;
    return "data:image/svg+xml;charset=utf-8," + encodeURIComponent(icon.value.replace(/currentColor/g, ink));
  }

  function initials(name) {
    var words = String(name || "?").trim().split(/\s+/);
    return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
  }

  // Where the marker of each placement sits on the example tile (the map's own places): x, y, radius.
  var AT = { icon: [50, 50, 18], fill: [50, 50, 18], wall: [50, 19, 15], corner: [78, 22, 13] };

  function drawPreview(icon) {
    if (!preview) return;
    var part = function (key) { return preview.querySelector('[data-preview="' + key + '"]'); };
    var placement = chosen("placement") || "icon";
    var custom = form.querySelector('input[name="colour_custom"]');
    var colour = (chosen("colour") === "custom" ? custom.value : chosen("colour")) || "#6b7280";
    var noEntry = form.querySelector('input[name="effect_no_entry"]');
    var covers = !!(noEntry && noEntry.checked); // a tile robots may not enter is painted solid
    var at = AT[placement] || AT.icon;
    var fill = part("fill"), disc = part("disc"), image = part("image"), text = part("text");
    fill.style.display = placement === "fill" ? "" : "none";
    fill.setAttribute("fill", colour);
    fill.setAttribute("opacity", covers ? "1" : ".55");
    part("wall").style.display = placement === "wall" ? "" : "none";
    part("glyph").setAttribute("transform", "translate(" + at[0] + " " + at[1] + ")");
    var framed = placement !== "fill"; // a marker sits in a disc; a fill has its icon on the colour
    disc.style.display = framed ? "" : "none";
    disc.setAttribute("r", at[2]);
    disc.setAttribute("stroke", colour);
    var r = framed ? at[2] * 0.62 : 20;
    var ink = framed || !covers ? colour : "#fff";
    image.style.display = text.style.display = "none";
    if (icon && icon.kind !== "text") {
      ["x", "y"].forEach(function (a) { image.setAttribute(a, -r); });
      image.setAttribute("width", 2 * r);
      image.setAttribute("height", 2 * r);
      image.setAttribute("href", imageSrc(icon, ink));
      image.style.display = "";
    } else if (icon || framed || !covers) {
      var plain = !framed && !icon; // initials on a fill: white, edged in the colour
      text.textContent = icon ? icon.value : initials(nameInput && nameInput.value);
      text.setAttribute("font-size", r * (icon ? 1.5 : 1.15));
      text.setAttribute("fill", plain ? "#fff" : ink);
      text.setAttribute("stroke", plain ? colour : "none");
      text.setAttribute("stroke-width", plain ? "0.5" : "0");
      text.style.display = "";
    }
  }

  function refreshIcon() {
    drawPreview(currentIcon());
  }

  function showFileName() {
    if (fileName) fileName.textContent = fileInput && fileInput.files && fileInput.files[0] ? fileInput.files[0].name : "";
  }

  if (fileInput) {
    fileInput.addEventListener("change", function () {
      if (fileUrl) URL.revokeObjectURL(fileUrl);
      fileUrl = fileInput.files && fileInput.files[0] ? URL.createObjectURL(fileInput.files[0]) : null;
      showFileName();
    });
  }
  if (uploadButton && fileInput) uploadButton.addEventListener("click", function () { fileInput.click(); });

  // --- what the placement allows: an effect or role with data-placements is off elsewhere -------
  function applyScope() {
    var placement = chosen("placement") || "icon";
    form.querySelectorAll("[data-placements]").forEach(function (input) {
      var on = input.dataset.placements.split(" ").indexOf(placement) >= 0;
      input.disabled = !on;
      if (!on && input.checked) {
        input.checked = false;
        if (input.type === "radio") { // a role that is off falls back to "No role"
          var none = form.querySelector('input[name="' + input.name + '"][value=""]');
          if (none) none.checked = true;
        }
      }
      var why = form.querySelector('[data-reason-of="' + input.id + '"]');
      if (why) why.hidden = on;
    });
  }
  form.addEventListener("change", applyScope);
  applyScope();

  // A chosen file wins on the server, so another icon choice (or typed characters) lets go of the file.
  function letGoOfFile(e) {
    var other = (e.target.name === "icon" && e.target.value !== "upload") || e.target === textInput;
    if (other && fileInput) {
      fileInput.value = "";
      fileUrl = null;
      showFileName();
    }
    refreshIcon();
  }
  form.addEventListener("change", letGoOfFile);
  form.addEventListener("input", letGoOfFile);
  if (preview) refreshIcon();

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
  var fields;
  try { fields = JSON.parse(store.value || "[]"); } catch (e) { fields = []; }
  window.RCJRescueFields.mount({
    holder: holder,
    addButton: form.querySelector("[data-add-field]"),
    fields: fields,
    onChange: function () { store.value = JSON.stringify(fields); },
    emptyText: "No hand fields yet.", // not translated: organizers only
  });
})();
