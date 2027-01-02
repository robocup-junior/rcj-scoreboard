// The stage publish table (templates/soccer/publish.html): ticking, the section header boxes,
// and the apply button that is only live while something is ticked.
(function () {
  "use strict";
  var form = document.getElementById("publish-form");
  var button = document.getElementById("publish-selected");
  if (!form || !button) return;

  function boxes() { return Array.prototype.slice.call(form.querySelectorAll("input[name=match_ids]")); }
  function heads() { return Array.prototype.slice.call(form.querySelectorAll(".publish-all")); }
  function group(head) { return Array.prototype.slice.call(form.querySelectorAll("input." + head.dataset.group)); }

  // One place that reads the ticks: the apply button, and each section header (ticked when all
  // its matches are, half-way when some are).
  // D-V1-15: an action that replaces what teams see says what it replaces, with the names.
  function names(list) {
    var labels = list.map(function (c) { return c.dataset.label; });
    if (labels.length <= 8) return labels.join(", ");
    return interpolate(gettext("%(names)s and %(count)s more"),
      { names: labels.slice(0, 8).join(", "), count: labels.length - 8 }, true);
  }
  function confirmText(verb) {
    var ticked = boxes().filter(function (c) { return c.checked; });
    var changed = ticked.filter(function (c) { return c.dataset.state === "changed"; });
    var published = ticked.filter(function (c) { return c.dataset.state !== "internal"; });
    if (verb === "publish" && changed.length) {
      return interpolate(ngettext(
        "Publishing replaces what teams and the public see for %(count)s match (%(names)s) with their current times, fields and teams. Teams and followers are told about the changes.",
        "Publishing replaces what teams and the public see for %(count)s matches (%(names)s) with their current times, fields and teams. Teams and followers are told about the changes.",
        changed.length), { count: changed.length, names: names(changed) }, true);
    }
    if (verb === "unpublish" && published.length) {
      return interpolate(ngettext(
        "Unpublish %(count)s published match (%(names)s)? Teams and the public no longer see it and the published version is dropped.",
        "Unpublish %(count)s published matches (%(names)s)? Teams and the public no longer see them and the published version is dropped.",
        published.length), { count: published.length, names: names(published) }, true);
    }
    return "";
  }
  function sync() {
    var n = boxes().filter(function (c) { return c.checked; }).length;
    // The verb is a single pick list: its ticked row names the action.
    var verb = document.querySelector("#publish-verb input:checked");
    var name = verb ? verb.closest("[data-pl-row]").textContent.trim() : null;
    button.disabled = n === 0;
    // W-28: the button names what it will do and how many matches it covers.
    if (name) button.textContent = interpolate(
      n ? gettext("%(action)s (%(count)s selected)") : gettext("%(action)s (tick matches first)"), { action: name, count: n }, true);
    button.removeAttribute("data-confirm-button");
    var ask = confirmText(verb ? verb.value : "");
    if (ask && n) button.setAttribute("data-confirm-button", ask);
    heads().forEach(function (head) {
      var rows = group(head), n = rows.filter(function (c) { return c.checked; }).length;
      head.checked = rows.length > 0 && n === rows.length;
      head.indeterminate = n > 0 && n < rows.length;
    });
  }
  function setAll(on) { boxes().forEach(function (c) { c.checked = on; }); sync(); }

  boxes().forEach(function (c) { c.addEventListener("change", sync); });
  var verbSelect = document.getElementById("publish-verb");
  if (verbSelect) verbSelect.addEventListener("change", sync);
  sync();
  // Tick the children first, then sync: the other order left the button stale.
  heads().forEach(function (head) {
    head.addEventListener("change", function () {
      group(head).forEach(function (c) { c.checked = head.checked; });
      sync();
    });
  });
  document.getElementById("publish-select-all").addEventListener("click", function () { setAll(true); });
  document.getElementById("publish-clear").addEventListener("click", function () { setAll(false); });
  // "Select area": drag a rectangle over the table; every match row it touches gets ticked
  // (Shift or Ctrl adds to the ticks already there). One drag, then the mode switches off.
  var areaButton = document.getElementById("publish-select-area");
  var areaOn = false, box = null, start = null, shift = false;
  function setArea(on) {
    areaOn = on;
    form.classList.toggle("areamode", on);
    areaButton.setAttribute("aria-pressed", on ? "true" : "false");
    if (!on) endDrag();
  }
  function endDrag() {
    if (box) box.remove();
    box = start = null;
    form.querySelectorAll("tr.area-hit").forEach(function (r) { r.classList.remove("area-hit"); });
  }
  function rect(e) {
    return {
      left: Math.min(start.x, e.clientX), right: Math.max(start.x, e.clientX),
      top: Math.min(start.y, e.clientY), bottom: Math.max(start.y, e.clientY)
    };
  }
  function touched(r) {
    return boxes().filter(function (c) {
      var b = c.closest("tr").getBoundingClientRect();
      return !(b.right < r.left || b.left > r.right || b.bottom < r.top || b.top > r.bottom);
    });
  }
  areaButton.addEventListener("click", function () { setArea(!areaOn); });
  form.addEventListener("pointerdown", function (e) {
    if (!areaOn || e.button !== 0) return;
    e.preventDefault();
    start = { x: e.clientX, y: e.clientY };
    shift = e.shiftKey || e.ctrlKey || e.metaKey;
    box = document.createElement("div");
    box.className = "publish-areasel";
    document.body.appendChild(box);
    if (form.setPointerCapture) form.setPointerCapture(e.pointerId);
  });
  form.addEventListener("pointermove", function (e) {
    if (!box) return;
    var r = rect(e);
    box.style.cssText = "left:" + r.left + "px;top:" + r.top + "px;width:" + (r.right - r.left) + "px;height:" + (r.bottom - r.top) + "px";
    var hit = touched(r).map(function (c) { return c.closest("tr"); });
    form.querySelectorAll("tr.area-hit").forEach(function (row) { if (hit.indexOf(row) < 0) row.classList.remove("area-hit"); });
    hit.forEach(function (row) { row.classList.add("area-hit"); });
  });
  form.addEventListener("pointerup", function (e) {
    if (!box) return;
    var hit = touched(rect(e));
    if (!shift) boxes().forEach(function (c) { c.checked = false; });
    hit.forEach(function (c) { c.checked = true; });
    setArea(false);
    sync();
  });
  form.addEventListener("pointercancel", function () { setArea(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && areaOn) setArea(false); });

  window.rcjPublishTable = { boxes: boxes, sync: sync };
  sync();
})();
