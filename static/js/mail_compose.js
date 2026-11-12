// The "Send a mail" screen: the template picker, "Save as template…", the hand-in filter and the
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
  var setBody = function (html) {
    body.value = html;
    if (body._quill) { body._quill.clipboard.dangerouslyPasteHTML(html); }
  };
  pick.addEventListener("change", function () {
    var t = templates[pick.value];
    if (!t) { saveText.hidden = true; return; }
    subject.value = t.subject;
    setBody(t.html_body);
    purposeField.value = t.purpose || "";
    saveText.hidden = !t.purpose;
    saveText.textContent = t.purpose ? 'Save as the saved text "' + t.name + '"' : "";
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
      if (!res.ok) { say(res.json.error || "The template was not saved."); return; }
      var group = Array.prototype.find.call(pick.querySelectorAll("optgroup"), function (g) { return g.label === "Your templates"; });
      if (!group) {
        group = document.createElement("optgroup");
        group.label = "Your templates";
        pick.insertBefore(group, pick.querySelector('optgroup[label="System templates"]'));
      }
      var option = new Option(res.json.name, res.json.id, true, true);
      group.appendChild(option);
      templates[res.json.id] = { subject: subject.value, html_body: body.value, purpose: "", name: res.json.name };
      saveText.hidden = true;
      purposeField.value = "";
      nameBox.hidden = true;
      say('Saved as your template "' + res.json.name + '". It is in the Template list.');
    });
  });
  saveText.addEventListener("click", function () {
    var t = templates[pick.value];
    if (!t || !t.purpose) { return; }
    window.rcjConfirm('Replace the saved text "' + t.name + '" with this subject and body? Teams get the new text from the next message on.', function () {
      post(form.dataset.saveTextUrl, { purpose: t.purpose, subject: subject.value, html_body: body.value }).then(function (res) {
        if (!res.ok) { say(res.json.error || "The saved text was not replaced."); return; }
        t.subject = subject.value; t.html_body = body.value;
        say('The saved text "' + t.name + '" was replaced.');
      });
    }, 'Replace "' + t.name + '" with this text', { anchor: saveText });
  });
  var initialPurpose = purposeField.value;
  if (initialPurpose) {
    Object.keys(templates).forEach(function (id) {
      if (templates[id].purpose === initialPurpose) { pick.value = id; }
    });
    var chosen = templates[pick.value];
    if (chosen) { saveText.hidden = false; saveText.textContent = 'Save as the saved text "' + chosen.name + '"'; }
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
