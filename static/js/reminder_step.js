// The Reminders step (templates/notifications/_reminder_editor.html): the calendar's Reminders panel
// without a selection. Category first (Match preselected), then one place in the tree; the rows and
// the live line come from setup_reminders, "Save" writes that one level and says what it did.
(function () {
  "use strict";
  var root = document.querySelector("[data-reminder-step]");
  if (!root) return;
  var api = root.dataset.api;
  var category = root.querySelector("[data-rem-category]"); // a single pick list
  function categoryValue() {
    var box = category.querySelector('input[type="radio"]:checked');
    return box ? box.value : "";
  }
  var line = root.querySelector("[data-rem-line]");
  var now = root.querySelector("[data-rem-now]");
  var summary = root.querySelector("[data-rem-summary]");
  var errorBox = root.querySelector("[data-rem-error]");
  var toast = root.querySelector("[data-rem-toast]");
  var rowsBox = root.querySelector("[data-reminder-rows]");
  var atBox = root.querySelector("[data-reminder-at-rows]");
  var tree = root.querySelector("[data-rem-tree]");
  var timer = 0;
  var guard = false;
  var level = "everyone";
  var ready = false;
  var before = "";
  var token = ""; // what the rows in effect were when loaded or last saved

  function csrf() {
    var el = root.closest("body").querySelector("input[name=csrfmiddlewaretoken]");
    return el ? el.value : "";
  }

  function ticked() {
    return Array.prototype.slice.call(tree.querySelectorAll('input[name="level"]:checked'));
  }

  function currentLevel() {
    var boxes = ticked();
    return boxes.length ? boxes[boxes.length - 1].value : "everyone";
  }

  // One place at a time: the last tick wins and the others are cleared.
  tree.addEventListener("change", function (event) {
    if (guard || !event.target.matches('input[name="level"]')) return;
    guard = true;
    if (event.target.checked) {
      ticked().forEach(function (box) {
        if (box !== event.target) {
          box.checked = false;
          box.dispatchEvent(new Event("change", { bubbles: true }));
        }
      });
    }
    guard = false;
    level = currentLevel();
    load();
  });

  function split(minutes) {
    if (minutes % 1440 === 0) return [minutes / 1440, "days"];
    if (minutes % 60 === 0) return [minutes / 60, "hours"];
    return [minutes, "minutes"];
  }

  function fillRows(minutes, at) {
    var list = rowsBox.querySelector("[data-reminder-list]");
    list.innerHTML = "";
    (minutes || []).forEach(function (m) {
      var pair = split(m);
      var li = window.RCJReminderRows.append(rowsBox, pair[1]);
      li.querySelector('input[type="number"]').value = pair[0];
    });
    var times = atBox.querySelector("[data-once-list]");
    times.innerHTML = "";
    (at || []).forEach(function (value) {
      var li = document.createElement("li");
      li.className = "mb-1";
      li.innerHTML = '<input type="datetime-local" class="form-control form-control-sm d-inline-block" style="width: 14rem" name="rem_at"> <button type="button" class="btn btn-sm btn-outline-secondary" data-once-remove></button>';
      li.querySelector("button").textContent = pgettext("button", "Remove");
      li.querySelector("input").value = value;
      times.appendChild(li);
    });
  }

  function rows() {
    var out = [];
    rowsBox.querySelectorAll("[data-reminder-row]").forEach(function (li) {
      var n = parseInt(li.querySelector('input[type="number"]').value, 10);
      var unit = window.RCJReminderRows.unit(li);
      if (n > 0) out.push({ before: n * (unit === "days" ? 1440 : unit === "hours" ? 60 : 1) });
    });
    atBox.querySelectorAll('input[name="rem_at"]').forEach(function (input) {
      if (input.value) out.push({ at: input.value });
    });
    return out;
  }

  function show(message) {
    errorBox.hidden = !message;
    errorBox.textContent = message || "";
  }

  function paint(data) {
    line.textContent = interpolate(gettext("This sets the reminders for %(items)s"), { items: data.line }, true);
    now.textContent = interpolate(gettext("Now in effect: %(reminders)s"), { reminders: data.now }, true);
  }

  async function load() {
    ready = false;
    summary.hidden = true;
    show("");
    var url = api + "?category=" + encodeURIComponent(categoryValue()) + "&level=" + encodeURIComponent(level);
    var r = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
    var data = await r.json();
    if (!r.ok) return show((data.errors || [data.error || gettext("Could not load.")])[0]);
    paint(data);
    fillRows(data.rows, data.at);
    token = data.token;
    before = state();
    ready = true;
    toast.hidden = true;
  }

  async function send(verb, preview) {
    var r = await fetch(api, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf() },
      body: JSON.stringify({ category: categoryValue(), level: level, verb: verb, rows: rows(), token: token, preview: !!preview }),
    });
    var data = await r.json();
    if (!r.ok) {
      show((data.errors || [data.error || gettext("Nothing was saved.")])[0]);
      // Someone saved this level meanwhile: the draft rows stay, the newest ones open in a new tab.
      if (data.stale) {
        window.rcj.dialog.info({ title: gettext("Changed meanwhile"), body: data.error, latest: true, action: pgettext("button", "Close") });
      }
      return null;
    }
    show("");
    return data;
  }

  function bullets(data) {
    var ul = summary.querySelector("ul");
    ul.innerHTML = "";
    (data.bullets || []).forEach(function (text) {
      var li = document.createElement("li");
      li.textContent = text;
      ul.appendChild(li);
    });
    summary.hidden = !(data.bullets || []).length;
  }

  function preview() {
    clearTimeout(timer);
    timer = setTimeout(async function () {
      var data = await send("replace", true);
      if (data) bullets(data);
    }, 250);
  }

  root.addEventListener("input", preview);
  root.addEventListener("click", function (event) {
    if (event.target.closest("[data-reminder-add],[data-reminder-remove],[data-once-add],[data-once-remove]")) preview();
  });
  category.addEventListener("change", function (e) { if (e.target.type === "radio") load(); });

  function state() {
    return JSON.stringify({ category: categoryValue(), level: level, rows: rows() });
  }

  async function saveCurrent(verb) {
    if (!ready) { show(gettext("Wait for the current reminders to load before saving.")); return false; }
    clearTimeout(timer);
    try {
      var data = await send(verb, false);
      if (!data) return false;
      bullets(data);
      paint(data);
      fillRows(data.rows, data.at);
      token = data.token;
      before = state();
      root.removeAttribute("data-wizard-unsaved");
      toast.textContent = data.message;
      toast.hidden = false;
      return true;
    } catch (error) {
      show(gettext("Could not save the reminders. Stay here and try again."));
      return false;
    }
  }

  // The wizard saves this API editor alongside the page's ordinary dirty forms.
  root.wizardEditor = {
    dirty: function () { return !ready || root.hasAttribute("data-wizard-unsaved") || state() !== before; },
    save: function () { return saveCurrent("replace"); }
  };

  root.querySelectorAll("[data-rem-do]").forEach(function (button) {
    button.addEventListener("click", function () {
      var verb = button.dataset.remDo;
      if (verb === "remove") {
        window.rcjConfirm(gettext("Remove every reminder here? They fall back to nothing, not to the default."), function () { saveCurrent(verb); }, gettext("Remove all reminders here"), { danger: true, anchor: button });
        return;
      }
      saveCurrent(verb);
    });
  });

  load();
})();
