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

    var hidden = rcj.el("input", { type: "hidden", name: name + "__list" });
    fallback.querySelectorAll("select, input").forEach(function (el) { el.disabled = true; });
    fallback.hidden = true;

    var chosenList = rcj.el("ul", { class: "tiebreak-box" });
    var availList = rcj.el("ul", { class: "tiebreak-box" });
    root.append(
      rcj.el("div", { class: "tiebreak-js" },
        rcj.el("div", { class: "tiebreak-chosen" },
          rcj.el("div", { class: "tiebreak-box-title" }, "Order used after points (first = most important)"), chosenList),
        rcj.el("div", { class: "tiebreak-available" },
          rcj.el("div", { class: "tiebreak-box-title" }, "Available criteria"), availList)),
      hidden);
    var dragKey = null;

    function button(text, label, fn) {
      return rcj.el("button", { type: "button", "aria-label": label, onclick: fn }, text);
    }

    function move(key, delta) {
      var i = chosen.indexOf(key), j = i + delta;
      if (i < 0 || j < 0 || j >= chosen.length) return;
      chosen.splice(i, 1);
      chosen.splice(j, 0, key);
      render();
    }

    function item(key, isChosen) {
      var li = rcj.el("li", { class: "tiebreak-item", draggable: "true", "data-key": key },
        rcj.el("span", { class: "tiebreak-label" }, labels[key]));
      if (isChosen) {
        li.appendChild(button("↑", "Move " + labels[key] + " up", function () { move(key, -1); }));
        li.appendChild(button("↓", "Move " + labels[key] + " down", function () { move(key, 1); }));
        li.appendChild(button("×", "Remove " + labels[key], function () {
          chosen.splice(chosen.indexOf(key), 1);
          render();
        }));
      } else {
        li.appendChild(button("+", "Add " + labels[key], function () { chosen.push(key); render(); }));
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
      return rcj.el("li", { class: "tiebreak-empty" }, text);
    }

    function render() {
      availList.textContent = "";
      chosenList.textContent = "";
      var free = keys.filter(function (k) { return chosen.indexOf(k) < 0; });
      free.forEach(function (k) { availList.appendChild(item(k, false)); });
      if (!free.length) availList.appendChild(empty("All criteria are in use."));
      chosen.forEach(function (k) { chosenList.appendChild(item(k, true)); });
      if (!chosen.length) chosenList.appendChild(empty("Empty: points only."));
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

    dropTarget(availList, function () {
      var i = chosen.indexOf(dragKey);
      if (i >= 0) chosen.splice(i, 1);
      render();
    });
    dropTarget(chosenList, function (e) {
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

  document.querySelectorAll("[data-tiebreak-editor]").forEach(init);
})();
