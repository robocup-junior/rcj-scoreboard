// People, "What this means right now": the sentences, the red warning and the grey note as the
// two switches of the page are ticked, before anything is saved. The page ships what the box says
// for each state (core.people.join_links.join_summary), keyed by the two switches.
(function () {
  "use strict";

  var box = document.querySelector("[data-join-box]");
  var states = rcj.data("join-states");
  // General (the volunteer form switch) and Approvals are separate forms.
  var forms = document.querySelectorAll("form[data-join-settings]");
  if (!box || !states || !forms.length) return;

  function on(name) {
    return document.querySelector('form[data-join-settings] input[name="' + name + '"]').checked ? "1" : "0";
  }

  function render() {
    var state = states[on("accept_volunteer_requests") + on("show_join_link_to_members")];
    var warning = box.querySelector("[data-join-warning]");
    var note = box.querySelector("[data-join-note]");
    box.querySelector("[data-join-lines]").replaceChildren(...state.lines.map(function (line) {
      return rcj.el("li", null, line);
    }));
    box.querySelector("[data-join-warning-text]").textContent = state.warning;
    warning.hidden = !state.warning;
    // "Mark as done" belongs to the saved state: hide it while switches are changed unsaved.
    var done = warning.querySelector("[data-join-done]");
    if (done) done.hidden = true;
    note.textContent = state.note;
    note.hidden = !state.note;
  }

  forms.forEach(function (form) { form.addEventListener("change", render); });
})();
