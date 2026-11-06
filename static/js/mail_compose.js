// The "Send a mail" screen: the template picker, "Save as template…", the audience tree, the
// hand-in filter and the live recipients block. The tree compiles itself into the hidden
// ``audience`` field (the shape of F §1); the server evaluates it and renders the recipients.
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
    if (!window.confirm('Replace the saved text "' + t.name + '" with this subject and body? Teams get the new text from the next mail on.')) { return; }
    post(form.dataset.saveTextUrl, { purpose: t.purpose, subject: subject.value, html_body: body.value }).then(function (res) {
      if (!res.ok) { say(res.json.error || "The saved text was not replaced."); return; }
      t.subject = subject.value; t.html_body = body.value;
      say('The saved text "' + t.name + '" was replaced.');
    });
  });
  var initialPurpose = purposeField.value;
  if (initialPurpose) {
    Object.keys(templates).forEach(function (id) {
      if (templates[id].purpose === initialPurpose) { pick.value = id; }
    });
    var chosen = templates[pick.value];
    if (chosen) { saveText.hidden = false; saveText.textContent = 'Save as the saved text "' + chosen.name + '"'; }
  }

  // ---- the audience tree --------------------------------------------------------------------
  var tree = $("#audience-tree");
  var nodes = $$("li", tree);
  var box = function (li) { return li.querySelector(":scope > label > input[type=checkbox]"); };
  var kids = function (li) {
    var ul = li.querySelector(":scope > ul");
    return ul ? Array.prototype.slice.call(ul.children).filter(function (c) { return c.tagName === "LI"; }) : [];
  };
  var terminals = function (li) {
    var k = kids(li);
    if (!k.length) { return [li]; }
    return k.reduce(function (all, c) { return all.concat(terminals(c)); }, []);
  };
  var leafKey = function (li) { return li.dataset.leaf ? li.dataset.leaf + ":" + li.dataset.pk : ""; };
  var setTerminal = function (li, on) {
    box(li).checked = on;
    var key = leafKey(li);
    if (key) {  // a person is one value, wherever the tree lists them
      nodes.forEach(function (other) { if (leafKey(other) === key) { box(other).checked = on; } });
    }
  };
  var refresh = function () {
    nodes.forEach(function (li) {
      var t = terminals(li), on = t.filter(function (x) { return box(x).checked; }).length;
      var b = box(li);
      b.checked = on === t.length;
      b.indeterminate = on > 0 && on < t.length;
    });
  };
  tree.addEventListener("change", function (event) {
    var b = event.target;
    if (b.matches("[data-contact]")) { changed(); return; }
    var li = b.closest("li");
    terminals(li).forEach(function (t) { setTerminal(t, b.checked); });
    refresh();
    changed();
  });

  var compile = function () {
    var sections = [], people = [];
    var sectionObjects = {};
    var section = function (li, d, kind) {
      var key = kind + ":" + d;
      if (!sectionObjects[key]) {
        var contacts = $$("[data-contact]", li).filter(function (c) { return c.checked; }).map(function (c) { return c.dataset.contact; });
        sectionObjects[key] = { kind: kind, discipline: d || null, leagues: [], teams: [], people: [] };
        if (kind === "teams") { sectionObjects[key].contacts = contacts; }
        sections.push(sectionObjects[key]);
      }
      return sectionObjects[key];
    };
    $$('li[data-node="section"]', tree).forEach(function (li) {
      var d = li.dataset.discipline, kind = li.dataset.kind, t = terminals(li);
      var checked = t.filter(function (x) { return box(x).checked; });
      if (!checked.length) { return; }
      var s = section(li, d, kind);
      if (checked.length === t.length) { s.all = true; return; }
      kids(li).forEach(function (lg) {
        var lt = terminals(lg), lc = lt.filter(function (x) { return box(x).checked; });
        if (!lc.length) { return; }
        if (lc.length === lt.length) { s.leagues.push(+lg.dataset.pk); return; }
        lc.forEach(function (leaf) {
          if (leaf.dataset.leaf === "team") { s.teams.push(+leaf.dataset.pk); }
          else if (leaf.dataset.leaf === "referee" && s.people.indexOf(+leaf.dataset.pk) < 0) { s.people.push(+leaf.dataset.pk); }
        });
      });
    });
    $$("[data-person]").forEach(function (p) { if (p.checked) { people.push(+p.dataset.person); } });
    return { sections: sections, people: people };
  };

  var apply = function (audience) {
    var teamIds = [];
    (audience.sections || []).forEach(function (s) {
      var secs = $$('li[data-node="section"][data-kind="' + s.kind + '"]', tree).filter(function (li) {
        return s.discipline === null || s.discipline === undefined ? true : li.dataset.discipline === (s.discipline || "");
      });
      if (s.discipline === null && s.kind !== "teams") { secs = secs.filter(function (li) { return li.dataset.discipline === ""; }); }
      secs.forEach(function (li) {
        if (s.all) { terminals(li).forEach(function (t) { setTerminal(t, true); }); }
        (s.leagues || []).forEach(function (pk) {
          kids(li).forEach(function (lg) { if (+lg.dataset.pk === pk) { terminals(lg).forEach(function (t) { setTerminal(t, true); }); } });
        });
        if (s.contacts) {
          $$("[data-contact]", li).forEach(function (c) { c.checked = s.contacts.indexOf(c.dataset.contact) >= 0; });
        }
      });
      (s.teams || []).forEach(function (pk) { teamIds.push(pk); });
      (s.people || []).forEach(function (pk) {
        nodes.forEach(function (li) { if (leafKey(li) === "referee:" + pk) { setTerminal(li, true); } });
      });
    });
    nodes.forEach(function (li) { if (li.dataset.leaf === "team" && teamIds.indexOf(+li.dataset.pk) >= 0) { setTerminal(li, true); } });
    (audience.people || []).forEach(function (pk) {
      var p = $('[data-person="' + pk + '"]'); if (p) { p.checked = true; }
    });
    refresh();
  };

  var search = $("#people-search");
  if (search) {
    search.addEventListener("input", function () {
      var q = search.value.toLowerCase();
      $$("[data-person-row]").forEach(function (row) { row.hidden = q && row.textContent.toLowerCase().indexOf(q) < 0; });
    });
    $("#people-list").addEventListener("change", function () { changed(); });
  }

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
    data.append("audience", $("#audience-json").value);
    data.append("handin", $('input[name="handin"]:checked').value);
    itemBoxes.forEach(function (b) { if (b.checked && !b.disabled) { data.append("items", b.value); } });
    (keepExcluded ? excluded() : (rule.excluded || []).map(String)).forEach(function (pk) { data.append("excluded", pk); });
    fetch(form.dataset.recipientsUrl, { method: "POST", body: data, credentials: "same-origin" })
      .then(function (r) { return r.text(); })
      .then(function (html) { recipients.innerHTML = html; });
  };
  var changed = function () {
    $("#audience-json").value = JSON.stringify(compile());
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
  form.addEventListener("submit", function () { $("#audience-json").value = JSON.stringify(compile()); });

  apply(rule.audience || {});
  $("#audience-json").value = JSON.stringify(compile());
  syncItems();
  request(false);
})();
