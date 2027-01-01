/* The element type form: the victim type and the options table appear for the chosen input,
 * typing icon characters or choosing an icon file picks that icon (the file box opens
 * from "Upload SVG or PNG..."; "No icon" clears both), the colour picker is the last swatch and
 * picks itself, an effect or role that is valid on some placements only (data-placements, drawn from
 * the scope registries of rescue/elements/schema.py) is off with its reason while the placement says
 * otherwise, a live preview draws the type on an example tile after its placement, colour and icon,
 * the group's text box shows when "New group..." is picked, and the options are a table of rows
 * (add, move, remove; name, values in the rules, icon) kept in one hidden JSON input the server
 * reads, each with its own file box. */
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
      text.setAttribute("font-size", r * (!icon ? 1.15 : [...icon.value].length > 2 ? 1 : 1.5));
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

  // --- options ---------------------------------------------------------------------------------
  var box = form.querySelector("[data-options]");
  var store = form.querySelector('input[name="options_json"]');
  var data = document.getElementById("element-option-table");
  if (!box || !store || !data) return;
  var table = JSON.parse(data.textContent);
  var head = box.querySelector("[data-options-head]");
  var body = box.querySelector("[data-options-body]");
  var rows;
  try { rows = JSON.parse(store.value || "[]"); } catch (e) { rows = []; }
  var files = {}; // row id -> its <input type=file>, kept while the table is drawn again
  var urls = {}; // row id -> object URL of the chosen file
  var NONE = "__none__";
  var serial = 0;

  function save() { store.value = JSON.stringify(rows); }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") node.textContent = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { node.appendChild(c); });
    return node;
  }

  function columns() { return table.inputs[chosen("link_input")]; }

  function newId() {
    serial += 1;
    return "o" + Date.now().toString(36) + serial;
  }

  function newRow(name, values) {
    return { id: newId(), name: name, values: values, none: false, shown: "", text: "", sum: "other" };
  }

  function select(attrs, items, value) {
    var node = el("select", Object.assign({ class: "form-select form-select-sm" }, attrs));
    items.forEach(function (item) {
      var o = el("option", { value: item[0], text: item[1] });
      if (String(item[0]) === String(value)) o.selected = true;
      node.appendChild(o);
    });
    return node;
  }

  // The rings a row's total gives, as the map card draws them (ringsOf in rescue_editor_doc.js).
  function ringsOf(row) {
    var states = {};
    rows.forEach(function (o) {
      if (o.shown === "rings" && String(o.sum) !== "other") states[o.sum] = Number(o.sum);
    });
    var colours = {};
    Object.keys(table.rings.colours).sort().forEach(function (c) { colours[c] = table.rings.colours[c]; });
    var rule = { colours: colours, count: table.rings.count, states: states, other: "other" };
    return window.RCJRings.pattern(String(row.sum), rule, function () { return 0; });
  }

  // The picture of a row's icon, as the map draws it: a data URI, characters or rings.
  function picture(row) {
    var cell = el("span", { class: "option-picture", "aria-hidden": "true" });
    var src = urls[row.id] || (row.shown === "keep" ? table.kept[row.id] : null);
    table.icons.forEach(function (i) { if (i.key === row.shown) src = i.src; });
    var own = row.shown === "" ? currentIcon() : null; // the type's icon
    if (own && own.kind !== "text") src = imageSrc(own, "#111827");
    if (src) cell.appendChild(el("img", { src: src, alt: "" }));
    else if (row.shown === "rings") {
      var mark = el("span", { class: "option-rings" });
      mark.style.background = window.RCJRings.background(ringsOf(row));
      cell.appendChild(mark);
    }
    else cell.textContent = row.shown === "text" ? row.text : own ? own.value : initials(nameInput && nameInput.value);
    return cell;
  }

  function iconChoices(row) {
    var list = [["", "The type's icon"]].concat(table.icons.map(function (i) { return [i.key, i.label]; }));
    list.push(["text", "Characters"]);
    if (row.shown === "keep" || table.kept[row.id]) list.push(["keep", "Stored file"]);
    if (row.shown === "upload") list.push(["upload", "Your file"]);
    list.push(["rings", "Rings"]);
    return list;
  }

  function fileBox(row) {
    if (!files[row.id]) {
      var input = el("input", { type: "file", class: "d-none", name: "option_file_" + row.id, accept: ".svg,.png,image/svg+xml,image/png", tabindex: "-1" });
      input.addEventListener("change", function () {
        if (urls[row.id]) URL.revokeObjectURL(urls[row.id]);
        delete urls[row.id];
        if (!input.files[0]) return;
        urls[row.id] = URL.createObjectURL(input.files[0]);
        row.shown = "upload";
        draw();
      });
      files[row.id] = input;
    }
    return files[row.id];
  }

  function move(n, by) {
    rows.splice(n + by, 0, rows.splice(n, 1)[0]);
  }

  function button(text, label, off, act, run) {
    var b = el("button", { type: "button", class: "btn btn-sm btn-outline-secondary", "aria-label": label, "data-act": act, text: text });
    if (off) b.disabled = true;
    b.addEventListener("click", run);
    return b;
  }

  function line(row, n, cols) {
    var called = row.name || "option " + (n + 1);
    var tr = el("tr", { "data-option-row": row.id });
    tr.appendChild(el("td", {}, [picture(row)]));
    var name = el("input", { type: "text", class: "form-control form-control-sm", maxlength: "200", "aria-label": "Name of option " + (n + 1), "data-key": "name" });
    name.value = row.name;
    name.addEventListener("input", function () { row.name = name.value; save(); });
    tr.appendChild(el("td", { "data-label": "Option" }, [name]));
    cols.forEach(function (col, c) {
      var items = col.choices.concat([["", "Not in the rules"]]);
      if (c === 0) items.push([NONE, "No victim"]);
      var value = row.none ? (c === 0 ? NONE : "") : row.values[col.key] || "";
      var pick = select({ "aria-label": col.label + " of " + called, "data-key": col.key }, items, value);
      if (row.none && c > 0) pick.disabled = true;
      pick.addEventListener("change", function () {
        row.none = pick.value === NONE;
        if (row.none) row.values = {};
        else row.values[col.key] = pick.value;
        draw();
      });
      tr.appendChild(el("td", { "data-label": col.label }, [pick]));
    });
    var shown = select({ "aria-label": "Icon of " + called, "data-key": "shown" }, iconChoices(row), row.shown);
    shown.addEventListener("change", function () {
      row.shown = shown.value;
      var input = files[row.id];
      if (input && row.shown !== "upload") {
        input.value = "";
        delete urls[row.id];
      }
      if (row.shown === "rings") {
        var taken = rows.filter(function (o) { return o !== row && o.shown === "rings"; }).map(function (o) { return String(o.sum); });
        row.sum = ["2", "1", "0", "other"].filter(function (s) { return taken.indexOf(s) < 0; })[0] || "other";
      }
      draw();
    });
    var icon = el("div", { class: "d-flex gap-1 align-items-center" }, [shown]);
    if (row.shown === "text") {
      var chars = el("input", { type: "text", class: "form-control form-control-sm option-chars", maxlength: "3", "aria-label": "Characters for " + called, "data-key": "text" });
      chars.value = row.text;
      chars.addEventListener("input", function () {
        row.text = chars.value;
        save();
        tr.querySelector(".option-picture").textContent = row.text;
      });
      icon.appendChild(chars);
    }
    if (row.shown === "rings") {
      var total = select({ "aria-label": "Ring total of " + called, "data-key": "sum" }, [["2", "total 2"], ["1", "total 1"], ["0", "total 0"], ["other", "any other total"]], row.sum);
      total.addEventListener("change", function () {
        rows.forEach(function (o) { // two options never share a total
          if (o !== row && o.shown === "rings" && String(o.sum) === total.value) o.sum = row.sum;
        });
        row.sum = total.value;
        draw();
      });
      icon.appendChild(total);
    }
    var input = fileBox(row);
    icon.appendChild(button("Upload...", "Upload an icon for " + called, false, "upload", function () { input.click(); }));
    icon.appendChild(input);
    tr.appendChild(el("td", { "data-label": "Icon on the map" }, [icon]));
    tr.appendChild(el("td", {}, [el("div", { class: "d-flex gap-1" }, [
      button("\u2191", "Move " + called + " up", n === 0, "up", function () { move(n, -1); draw(); }),
      button("\u2193", "Move " + called + " down", n === rows.length - 1, "down", function () { move(n, 1); draw(); }),
      button("\u2715", "Remove " + called, cols.length > 0 && rows.length === 1, "remove", function () { rows.splice(n, 1); draw(); }),
    ])]));
    return tr;
  }

  // Draw the table again; the focus stays on the same control of the same row.
  function draw() {
    var cols = columns();
    box.hidden = !cols;
    if (!cols) return;
    var focus = body.contains(document.activeElement) ? document.activeElement : null;
    var at = focus && {
      n: focus.closest("[data-option-row]").sectionRowIndex,
      row: focus.closest("[data-option-row]").getAttribute("data-option-row"),
      key: focus.getAttribute("data-key"),
      act: focus.getAttribute("data-act"),
    };
    var tr = el("tr", {});
    ["", "Option"].concat(cols.map(function (c) { return c.label; }), ["Icon on the map", ""]).forEach(function (t) {
      tr.appendChild(el("th", { scope: "col", text: t }));
    });
    head.replaceChildren(tr);
    body.replaceChildren.apply(body, rows.map(function (row, n) { return line(row, n, cols); }));
    save();
    if (at) {
      var same = body.querySelector('[data-option-row="' + at.row + '"]');
      var again = same && same.querySelector(at.key ? '[data-key="' + at.key + '"]' : '[data-act="' + at.act + '"]');
      // its button is off now, or its row is gone: stay as near as there is
      if (!again || again.disabled) {
        var near = same || body.rows[Math.min(at.n, body.rows.length - 1)];
        again = near && near.querySelector(same ? "[data-act]:not([disabled])" : '[data-key="name"]');
      }
      if (again) again.focus();
    }
  }

  box.querySelector("[data-add-option]").addEventListener("click", function () {
    rows.push(newRow("", {}));
    draw();
    body.lastElementChild.querySelector('[data-key="name"]').focus();
  });
  // A list that has choice fields starts with one option for each choice of the first one.
  function start() {
    var cols = columns();
    if (cols && cols.length && !rows.length) {
      rows = cols[0].choices.map(function (c) {
        var values = {};
        values[cols[0].key] = c[0];
        return newRow(c[1], values);
      });
    }
    draw();
  }
  var linked = chosen("link_input");
  var kept = {}; // input id -> its rows, so switching back finds them
  form.addEventListener("change", function (e) {
    if (e.target.name === "link_input") {
      kept[linked] = rows;
      linked = e.target.value;
      rows = kept[linked] || [];
      start();
    }
    else if (/^icon/.test(e.target.name)) draw(); // the rows that show the type's icon
  });
  start();
})();
