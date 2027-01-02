// People, "What this means right now": recompute the sentences and the
// grey note as the Approvals switches are ticked, before anything is saved. The words come
// from the server (core.people.join_summary.SENTENCES, embedded as #join-model), so they exist
// once; this file only repeats the rules of core.people.join_summary.join_summary.
(function () {
  "use strict";

  var box = document.querySelector("[data-join-box]");
  var modelEl = document.getElementById("join-model");
  // General (the volunteer form switch) and Approvals are separate forms.
  var forms = document.querySelectorAll("form[data-join-settings]");
  if (!box || !modelEl || !forms.length) return;
  var model = JSON.parse(modelEl.textContent);
  var S = model.sentences;

  function on(name) {
    var el = document.querySelector('form[data-join-settings] input[name="' + name + '"]');
    if (!el) return !!(model.saved && model.saved[name]);  // set on another page
    return el.checked;
  }
  function fill(text, vars) {
    return text.replace(/\{(\w+)\}/g, function (_, k) { return vars[k] === undefined ? "" : vars[k]; });
  }

  function compute() {
    var accept = on("accept_volunteer_requests");
    var show = on("show_join_link_to_members");
    var formOpen = accept && model.is_public && !model.is_archived;
    var live = model.links.filter(function (l) { return l.live; });
    var lines = [
      model.who_decides,
      formOpen ? S.form_on : accept ? S.form_private : S.form_off,
    ];
    live.forEach(function (l) {
      if (l.at_once) lines.push(fill(S.link_at_once, { link: l.label, roles: l.roles }));
      else if (l.has_roles) lines.push(fill(S.link_waits, { link: l.label, roles: l.roles }));
      else lines.push(fill(S.link_waits_no_roles, { link: l.label }));
    });
    if (!live.length) lines.push(S.links_none);
    if (!show) lines.push(S.shown_off);
    else if (!live.length) lines.push(S.shown_on_no_link);
    else lines.push(S.shown_on_staff);

    var waitSource = formOpen || live.some(function (l) { return !l.at_once; });
    // A link naming several sports is shown only to people who hold all of them.
    var direct = show && live.some(function (l) { return l.at_once && l.sports <= 1; });
    var note = !waitSource && !direct ? S.note : "";
    return { lines: lines, note: note };
  }

  var noteEl = box.querySelector("[data-join-note]");
  var list = box.querySelector("[data-join-lines]");

  function render() {
    var out = compute();
    list.replaceChildren.apply(list, out.lines.map(function (t) {
      var li = document.createElement("li");
      li.textContent = t;
      return li;
    }));
    noteEl.textContent = out.note;
    noteEl.hidden = !out.note;
  }

  forms.forEach(function (form) { form.addEventListener("change", render); });
})();
