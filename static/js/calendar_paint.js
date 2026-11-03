// Paint mode: choose a range of quarter-hour cells, then the form's Apply sends it.
// Mouse: press on a cell and drag. Touch: tap the first cell, then the last. Keyboard:
// arrows move, Shift+arrows extend, Enter starts and ends, Escape cancels. The From and To
// inputs always work without any of this.
(function () {
  "use strict";
  var form = document.querySelector("[data-paint-form]");
  if (!form) return;
  var cells = Array.prototype.slice.call(document.querySelectorAll("[data-cell]"));
  if (!cells.length) return;
  var startInput = form.querySelector("[data-paint-start]");
  var endInput = form.querySelector("[data-paint-end]");
  var status = form.querySelector("[data-paint-status]");
  var anchor = null; // index of the first chosen cell
  var focus = null;
  var dragging = false;

  function show(a, b) {
    cells.forEach(function (c, i) {
      c.classList.toggle("is-picked", a !== null && i >= Math.min(a, b) && i <= Math.max(a, b));
    });
  }
  function commit(a, b) {
    var lo = Math.min(a, b), hi = Math.max(a, b);
    startInput.value = cells[lo].dataset.time;
    endInput.value = cells[hi].dataset.end === "24:00" ? "23:55" : cells[hi].dataset.end;
    status.textContent = "Painting " + startInput.value + " to " + endInput.value + ". Choose Apply.";
  }
  function reset() {
    anchor = focus = null; dragging = false; show(null, null);
    status.textContent = "";
  }
  function roving(index) {
    cells.forEach(function (c, i) { c.tabIndex = i === index ? 0 : -1; });
    cells[index].focus();
  }

  cells.forEach(function (cell, index) {
    cell.addEventListener("pointerdown", function (event) {
      if (event.pointerType === "mouse") {
        if (event.button !== 0) return;
        anchor = focus = index; dragging = true; show(index, index);
        event.preventDefault();
      }
    });
    cell.addEventListener("pointerenter", function () {
      if (dragging) { focus = index; show(anchor, index); }
    });
    cell.addEventListener("click", function (event) {
      // A mouse press-and-drag is finished on pointerup; a click with detail 0 is the keyboard.
      if (event.pointerType === "mouse" || event.detail === 0) return;
      if (anchor === null) {
        anchor = focus = index; show(index, index);
        status.textContent = "Start " + cell.dataset.time + ". Now choose the last quarter hour.";
      } else {
        commit(anchor, index); show(anchor, index); anchor = null;
      }
    });
    cell.addEventListener("keydown", function (event) {
      var step = { ArrowDown: 1, ArrowUp: -1, ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (step) {
        event.preventDefault();
        var next = Math.max(0, Math.min(cells.length - 1, index + step));
        roving(next);
        if (event.shiftKey && anchor !== null) { focus = next; show(anchor, next); commit(anchor, next); }
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (anchor === null) {
          anchor = focus = index; show(index, index);
          status.textContent = "Start " + cell.dataset.time + ". Move, then press Enter to end.";
        } else { commit(anchor, index); show(anchor, index); anchor = null; }
      } else if (event.key === "Escape") {
        reset();
      }
    });
  });
  document.addEventListener("pointerup", function () {
    if (dragging) {
      dragging = false;
      if (anchor !== null && focus !== null) { commit(anchor, focus); anchor = null; }
    }
  });
})();
