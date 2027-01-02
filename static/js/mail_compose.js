// The "Send a message" screen: the template picker, "Save as template…", the hand-in filter and the
// live recipients block. The audience tree is the shared one (static/js/audience_tree.js, the
// same as the event form); this script reads its ticked values, posts them with the hand-in
// filter, and the server evaluates them and renders the recipients.
(function () {
  "use strict";

  var form = document.getElementById("compose-form");
  if (!form) { return; }
  var $ = function (sel, root) { return (root || form).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || form).querySelectorAll(sel)); };
  var csrf = $('input[name="csrfmiddlewaretoken"]').value;
  var rule = JSON.parse(form.dataset.rule || "{}");
  var templates = JSON.parse(form.dataset.templates || "{}");

  // ---- template picker --------------------------------------------------------------------
  var pick = $("#template-pick"), subject = $('[name="subject"]'), body = $('[name="html_body"]');
  var purposeField = $('[name="purpose"]'), saveText = $("#save-as-text"), status = $("#template-status");
  var say = function (text) { status.textContent = text; };
  var setBox = function (box, html) {
    box.value = html;
    if (box._quill) { box._quill.clipboard.dangerouslyPasteHTML(html); }
  };
  // The picker is a single pick list (radio rows, "None" is the blank one).
  var picked = function () {
    var box = pick.querySelector('input[type="radio"]:checked');
    return box ? box.value : "";
  };
  // A template saved here becomes a row of "Other message templates" (data-other-templates names the
  // heading; the last row while it is not there yet), picked.
  var addRow = function (value, text) {
    var heading = Array.prototype.find.call(pick.querySelectorAll("[data-pl-group]"), function (g) {
      var title = g.querySelector(".pl-title");
      return title && title.textContent.trim() === form.dataset.otherTemplates;
    });
    var row = document.createElement("div");
    row.className = "form-check pl-row";
    row.setAttribute("data-pl-row", "");
    var box = document.createElement("input");
    box.type = "radio";
    box.className = "form-check-input";
    box.name = "template_pick";
    box.value = value;
    box.id = "template-pick-new-" + value;
    var label = document.createElement("label");
    label.className = "form-check-label";
    label.htmlFor = box.id;
    label.textContent = text;
    row.appendChild(box);
    row.appendChild(label);
    (heading || pick.querySelector("[data-pl-scroll]")).appendChild(row);
    box.checked = true;
    if (pick.picklist) pick.picklist.refresh();
  };
  var saveTo = function (name) { return interpolate(gettext('Save to "%(name)s"'), { name: name }, true); };
  pick.addEventListener("change", function (e) {
    if (e.target.type !== "radio") return;
    var t = templates[picked()];
    if (!t) { saveText.hidden = true; return; }
    subject.value = t.subject;
    setBox(body, t.html_body);
    // The translations were of the text it replaces.
    $$('[name^="tr_"]').forEach(function (box) { setBox(box, ""); });
    purposeField.value = t.purpose || "";
    saveText.hidden = !t.purpose;
    saveText.textContent = t.purpose ? saveTo(t.name) : "";
  });
  var post = function (url, data) {
    var body = new URLSearchParams(data);
    return fetch(url, {
      method: "POST",
      headers: { "X-CSRFToken": csrf, "Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded" },
      body: body,
      credentials: "same-origin",
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, json: j }; }); });
  };
  var nameBox = $("#template-name-box");
  $("#save-as-template").addEventListener("click", function () { nameBox.hidden = false; $("#template-name").focus(); });
  $("#template-name-cancel").addEventListener("click", function () { nameBox.hidden = true; });
  $("#template-name-save").addEventListener("click", function () {
    post(form.dataset.saveTemplateUrl, {
      name: $("#template-name").value, subject: subject.value, html_body: body.value,
    }).then(function (res) {
      if (!res.ok) { say(res.json.error || gettext("The template was not saved.")); return; }
      addRow(res.json.id, res.json.name);
      templates[res.json.id] = { subject: subject.value, html_body: body.value, purpose: "", name: res.json.name };
      saveText.hidden = true;
      purposeField.value = "";
      nameBox.hidden = true;
      say(interpolate(gettext('Saved as your template "%(name)s". It is in the Template list.'), { name: res.json.name }, true));
    });
  });
  saveText.addEventListener("click", function () {
    var t = templates[picked()];
    if (!t || !t.purpose) { return; }
    var named = function (text) { return interpolate(text, { name: t.name }, true); };
    window.rcjConfirm(named(gettext('Replace the message template "%(name)s" with this subject and body? Teams get the new text from the next message on.')), function () {
      post(form.dataset.saveTextUrl, { purpose: t.purpose, subject: subject.value, html_body: body.value }).then(function (res) {
        if (!res.ok) { say(res.json.error || gettext("The message template was not replaced.")); return; }
        t.subject = subject.value; t.html_body = body.value;
        say(named(gettext('The message template "%(name)s" was replaced.')));
      });
    }, named(gettext('Replace "%(name)s" with this text')), { anchor: saveText });
  });
  var initialPurpose = purposeField.value;
  if (initialPurpose) {
    Object.keys(templates).forEach(function (id) {
      if (templates[id].purpose === initialPurpose) { pick.value = id; }
    });
    var chosen = templates[pick.value];
    if (chosen) { saveText.hidden = false; saveText.textContent = saveTo(chosen.name); }
  }

  // ---- the audience tree (the shared one) ----------------------------------------------------
  // Its values: the ticked rows (``audience``) and the Members / Mentors kinds that are on
  // (``audience__contacts``), in the encoding of core.audience.
  var audienceValues = function () {
    var out = [];
    $$('[data-audience-tree] input[type="checkbox"][name="audience"]').forEach(function (b) {
      if (b.checked && out.indexOf(b.value) < 0) { out.push(b.value); }
    });
    $$('[data-audience-tree] input[name="audience__contacts"]').forEach(function (h) {
      if (!h.disabled) { out.push(h.value); }
    });
    return out;
  };
  var treeRoot = $("[data-audience-tree]");

  // ---- hand-in filter and the live recipients ------------------------------------------------
  var recipients = $("#recipients"), pending = null;
  var itemBoxes = $$('input[name="items"]');
  var syncItems = function () {
    var on = $('input[name="handin"]:checked').value === "missing";
    itemBoxes.forEach(function (b) { b.disabled = !on; });
  };
  var excluded = function () {
    return $$("[data-team-tick]").filter(function (b) { return !b.checked; }).map(function (b) { return b.value; });
  };
  var request = function (keepExcluded) {
    var data = new FormData();
    data.append("csrfmiddlewaretoken", csrf);
    audienceValues().forEach(function (v) { data.append("audience", v); });
    data.append("handin", $('input[name="handin"]:checked').value);
    itemBoxes.forEach(function (b) { if (b.checked && !b.disabled) { data.append("items", b.value); } });
    (keepExcluded ? excluded() : (rule.excluded || []).map(String)).forEach(function (pk) { data.append("excluded", pk); });
    fetch(form.dataset.recipientsUrl, { method: "POST", body: data, credentials: "same-origin" })
      .then(function (r) { return r.text(); })
      .then(function (html) { recipients.innerHTML = html; });
  };
  var changed = function () {
    syncItems();
    window.clearTimeout(pending);
    pending = window.setTimeout(function () { request(false); rule.excluded = []; }, 150);
  };
  $$('input[name="handin"]').forEach(function (r) { r.addEventListener("change", changed); });
  itemBoxes.forEach(function (b) { b.addEventListener("change", changed); });
  recipients.addEventListener("change", function (event) {
    if (event.target.matches("[data-team-tick]")) { request(true); }
  });
  // The tick state survives a refresh through ``excluded``; the first refresh uses the rule's.
  if (treeRoot) {
    treeRoot.addEventListener("change", changed);
    treeRoot.addEventListener("picklist:change", changed);
  }

  syncItems();
  request(false);
})();
