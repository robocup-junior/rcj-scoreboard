// Ranking settings and scores save on change, or 500 ms after the last keystroke.
// A second edit on a card needs the token returned by its first save. Another card
// may save independently, but its redraw must not replace an unsaved draft.
(function () {
  "use strict";

  var root = document.querySelector("[data-swap-root]");
  if (!root || root.hasAttribute("data-rank-bound")) return;
  root.setAttribute("data-rank-bound", "");

  var timers = new Map();
  var saving = new Set();
  var dirty = new Set();
  var sent = new Map();

  function canRedraw() {
    return root.isConnected && !dirty.size;
  }

  function serialize(data) {
    return new URLSearchParams(data).toString();
  }

  function conflict(form, message) {
    form.setAttribute("data-rank-stale", "");
    // Soccer scores are outside the form, linked to it by their form attribute.
    Array.from(form.elements).forEach(function (field) { field.disabled = true; });
    var link = document.createElement("a");
    link.href = window.location.href;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = gettext("Open latest version in a new tab");
    var warning = document.createElement("div");
    warning.className = "alert alert-danger";
    warning.setAttribute("role", "alert");
    warning.append(message + " ", link);
    form.append(warning);
  }

  async function save(form) {
    window.clearTimeout(timers.get(form));
    timers.delete(form);
    if (!root.isConnected || saving.has(form) || form.hasAttribute("data-rank-stale")) return;
    var body = new FormData(form);
    var key = serialize(body);
    if (key === sent.get(form)) {
      dirty.delete(form);
      return;
    }
    dirty.add(form);
    saving.add(form);
    var response, data;
    try {
      response = await fetch(form.getAttribute("action") || window.location.href, {
        method: "POST",
        body: body,
        credentials: "same-origin",
        headers: { Accept: "application/json", "X-CSRFToken": window.rcj.csrf(), "X-Requested-With": "fetch" },
      });
      data = await response.json();
    } catch (error) {
      window.rcj.toast(gettext("Could not save."), { level: "error" });
      return;
    } finally {
      saving.delete(form);
    }
    if (!root.isConnected) return;
    var edited = serialize(new FormData(form)) !== key;
    if (!response.ok) {
      if (data.stale) conflict(form, data.error);
      else if (response.status === 400 && edited) {
        if (!timers.has(form)) save(form);
      } else window.rcj.toast(data.error || gettext("Could not save."), { level: "error" });
      return;
    }
    Object.entries(data.tokens || {}).forEach(function (pair) {
      form.elements[pair[0]].value = pair[1];
      body.set(pair[0], pair[1]);
    });
    sent.set(form, serialize(body));
    if (edited) {
      if (!timers.has(form)) save(form);
      return;
    }
    dirty.delete(form);
    window.rcj.toast(data.message || gettext("Saved"), { level: "success" });
    if (canRedraw()) window.rcj.refresh(canRedraw);
  }

  function formOf(event) {
    var form = event.target.form || event.target;
    return form.matches("form[data-rank-form]") ? form : null;
  }

  root.querySelectorAll("form[data-rank-form]").forEach(function (form) {
    sent.set(form, serialize(new FormData(form)));
  });
  root.addEventListener("input", function (event) {
    var form = formOf(event);
    if (!form || event.target.type !== "number") return;
    dirty.add(form);
    window.clearTimeout(timers.get(form));
    timers.set(form, window.setTimeout(function () { save(form); }, 500));
  });
  root.addEventListener("change", function (event) {
    var form = formOf(event);
    if (form) save(form);
  });
  root.addEventListener("submit", function (event) {
    var form = formOf(event);
    if (!form) return;
    event.preventDefault();
    save(form);
  });
})();
