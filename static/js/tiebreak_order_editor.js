// Tiebreak order editor: drag criteria from "Available" into the ordered list, reorder or
// remove them. Without this script the multi-select + order numbers still post. The result
// goes out as <name>__list (comma-separated); an empty list means "points only".
(function () {
  function init(root) {
    if (root.dataset.ready) return;
    root.dataset.ready = "1";
    var name = root.dataset.name;
    var labels = JSON.parse(root.dataset.criteria);
    var keys = Object.keys(labels);
    var fallback = root.querySelector("[data-tiebreak-fallback]");
    var select = fallback.querySelector("select");
    var positions = {};
    fallback.querySelectorAll("input[type=number]").forEach(function (input) {
      positions[input.name.replace(name + "__pos_", "")] = parseInt(input.value, 10) || 0;
    });
    var chosen = Array.prototype.filter
      .call(select.options, function (o) { return o.selected; })
      .map(function (o) { return o.value; })
      .sort(function (a, b) { return (positions[a] || 99) - (positions[b] || 99); });

    var hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = name + "__list";
    fallback.querySelectorAll("select, input").forEach(function (el) { el.disabled = true; });
    fallback.hidden = true;

    var ui = document.createElement("div");
    ui.className = "tiebreak-js";
    var availBox = box(gettext("Available criteria"));
    var chosenBox = box(gettext("Order used after points (first = most important)"));
    // H-N16: "Order used after points" top left, "Available criteria" right and a little lower.
    availBox.wrap.className = "tiebreak-available";
    chosenBox.wrap.className = "tiebreak-chosen";
    ui.appendChild(chosenBox.wrap);
    ui.appendChild(availBox.wrap);
    root.appendChild(ui);
    root.appendChild(hidden);
    var dragKey = null;

    function box(title) {
      var wrap = document.createElement("div");
      var t = document.createElement("div");
      t.className = "tiebreak-box-title";
      t.textContent = title;
      var list = document.createElement("ul");
      list.className = "tiebreak-box";
      wrap.appendChild(t);
      wrap.appendChild(list);
      return { wrap: wrap, list: list };
    }

    function button(text, label, fn) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = text;
      b.setAttribute("aria-label", label);
      b.addEventListener("click", fn);
      return b;
    }

    function move(key, delta) {
      var i = chosen.indexOf(key), j = i + delta;
      if (i < 0 || j < 0 || j >= chosen.length) return;
      chosen.splice(i, 1);
      chosen.splice(j, 0, key);
      render();
    }

    function item(key, isChosen) {
      var li = document.createElement("li");
      li.className = "tiebreak-item";
      li.draggable = true;
      li.dataset.key = key;
      var span = document.createElement("span");
      span.className = "tiebreak-label";
      span.textContent = labels[key];
      li.appendChild(span);
      function said(text) { return interpolate(text, { choice: labels[key] }, true); }
      if (isChosen) {
        li.appendChild(button("↑", said(gettext("Move %(choice)s up")), function () { move(key, -1); }));
        li.appendChild(button("↓", said(gettext("Move %(choice)s down")), function () { move(key, 1); }));
        li.appendChild(button("×", said(gettext("Remove %(choice)s")), function () {
          chosen.splice(chosen.indexOf(key), 1);
          render();
        }));
      } else {
        li.appendChild(button("+", said(gettext("Add %(choice)s")), function () { chosen.push(key); render(); }));
      }
      li.addEventListener("dragstart", function (e) {
        dragKey = key;
        li.classList.add("is-dragging");
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", key);
      });
      li.addEventListener("dragend", function () { dragKey = null; li.classList.remove("is-dragging"); });
      return li;
    }

    function empty(text) {
      var li = document.createElement("li");
      li.className = "tiebreak-empty";
      li.textContent = text;
      return li;
    }

    function render() {
      availBox.list.textContent = "";
      chosenBox.list.textContent = "";
      var free = keys.filter(function (k) { return chosen.indexOf(k) < 0; });
      free.forEach(function (k) { availBox.list.appendChild(item(k, false)); });
      if (!free.length) availBox.list.appendChild(empty(gettext("All criteria are in use.")));
      chosen.forEach(function (k) { chosenBox.list.appendChild(item(k, true)); });
      if (!chosen.length) chosenBox.list.appendChild(empty(gettext("Empty: points only.")));
      hidden.value = chosen.join(",");
    }

    function dropTarget(target, onDrop) {
      target.addEventListener("dragover", function (e) { e.preventDefault(); target.classList.add("is-over"); });
      target.addEventListener("dragleave", function () { target.classList.remove("is-over"); });
      target.addEventListener("drop", function (e) {
        e.preventDefault();
        target.classList.remove("is-over");
        if (dragKey) onDrop(e);
      });
    }

    dropTarget(availBox.list, function () {
      var i = chosen.indexOf(dragKey);
      if (i >= 0) chosen.splice(i, 1);
      render();
    });
    dropTarget(chosenBox.list, function (e) {
      var i = chosen.indexOf(dragKey);
      if (i >= 0) chosen.splice(i, 1);
      // Insert before the item the pointer is over, else at the end.
      var over = e.target.closest && e.target.closest(".tiebreak-item");
      var at = over && over.dataset.key !== dragKey ? chosen.indexOf(over.dataset.key) : -1;
      if (at < 0) chosen.push(dragKey);
      else chosen.splice(at, 0, dragKey);
      render();
    });
    render();
  }

  function initAll() {
    document.querySelectorAll("[data-tiebreak-editor]").forEach(init);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initAll);
  else initAll();
})();
