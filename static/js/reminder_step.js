// The Reminders step (templates/notifications/_reminder_editor.html): the calendar's Reminders panel
// without a selection. Category first (Match preselected), then one place in the tree; the rows and
// the live line come from setup_reminders, "Save" writes that one level and says what it did.
(function () {
  "use strict";
  var root = document.querySelector("[data-reminder-step]");
  if (!root) return;
  var api = root.dataset.api;
  var category = root.querySelector("[data-rem-category]"); // a single pick list
  var line = root.querySelector("[data-rem-line]");
  var now = root.querySelector("[data-rem-now]");
  var summary = root.querySelector("[data-rem-summary]");
  var errorBox = root.querySelector("[data-rem-error]");
  var toast = root.querySelector("[data-rem-toast]");
  var tree = root.querySelector("[data-rem-tree]");
  var timer = 0;
  var guard = false;
  var level = "everyone";
  var ready = false;
  var before = "";
  var token = ""; // what the rows in effect were when loaded or last saved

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

  function show(message) {
    errorBox.hidden = !message;
    errorBox.textContent = message || "";
  }

  function paint(data) {
    line.textContent = "This sets the reminders for " + data.line;
    now.textContent = "Now in effect: " + data.now;
  }

  async function load() {
    ready = false;
    summary.hidden = true;
    show("");
    var answer = await rcj.api.get(api, { category: rcj.picked(category), level: level });
    var data = answer.body;
    if (!answer.ok) return show((data.errors || [data.error || "Could not load."])[0]);
    paint(data);
    window.RCJReminderRows.fill(root, data.rows, data.at);
    token = data.token;
    before = state();
    ready = true;
    toast.hidden = true;
  }

  async function send(verb, preview) {
    var answer = await rcj.api.post(api, { category: rcj.picked(category), level: level, verb: verb, rows: window.RCJReminderRows.read(root), token: token, preview: preview });
    var data = answer.body;
    if (!answer.ok) {
      show((data.errors || [data.error || "Could not save the reminders. Stay here and try again."])[0]);
      // Someone saved this level meanwhile: the draft rows stay, the newest ones open in a new tab.
      if (data.stale) {
        rcj.dialog.info({ title: "Changed meanwhile", body: data.error, latest: true, action: "Close" });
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
      ul.appendChild(rcj.el("li", null, text));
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
    return JSON.stringify({ category: rcj.picked(category), level: level, rows: window.RCJReminderRows.read(root) });
  }

  async function saveCurrent(verb) {
    if (!ready) { show("Wait for the current reminders to load before saving."); return false; }
    clearTimeout(timer);
    var data = await send(verb, false);
    if (!data) return false;
    bullets(data);
    paint(data);
    window.RCJReminderRows.fill(root, data.rows, data.at);
    token = data.token;
    before = state();
    root.removeAttribute("data-wizard-unsaved");
    toast.textContent = data.message;
    toast.hidden = false;
    return true;
  }

  // The wizard saves this API editor alongside the page's ordinary dirty forms.
  root.wizardEditor = {
    dirty: function () { return !ready || root.hasAttribute("data-wizard-unsaved") || state() !== before; },
    save: function () { return saveCurrent("replace"); }
  };

  root.querySelectorAll("[data-rem-do]").forEach(function (button) {
    button.addEventListener("click", async function () {
      var verb = button.dataset.remDo;
      if (verb === "remove") {
        var yes = await rcj.dialog.confirm({
          body: "Remove every reminder here? They fall back to nothing, not to the default.",
          action: "Remove all reminders here", danger: true, anchor: button,
        });
        if (!yes) return;
      }
      saveCurrent(verb);
    });
  });

  load();
})();
