// "Register a team" in a region (templates/regional/team_form.html): the institution is picked
// from the list or typed as a new one. Only the part that shows is sent: the fields of the
// hidden part are disabled, so the form never posts both.
(function () {
  "use strict";

  function init() {
    const root = document.querySelector("[data-institution-choice]");
    if (!root) return;
    const parts = {
      pick: root.querySelector("[data-institution-part='pick']"),
      typed: root.querySelector("[data-institution-part='typed']"),
    };
    function show(name) {
      Object.keys(parts).forEach(function (key) {
        const part = parts[key];
        if (!part) return;
        part.hidden = key !== name;
        part.querySelectorAll("input, select, textarea").forEach(function (field) {
          field.disabled = key !== name;
        });
      });
    }
    root.addEventListener("click", function (event) {
      const link = event.target.closest("[data-institution-show]");
      if (!link) return;
      event.preventDefault();
      show(link.dataset.institutionShow);
      const first = parts[link.dataset.institutionShow].querySelector("input, select");
      if (first) first.focus();
    });
    show(root.dataset.institutionChoice === "typed" || !parts.pick ? "typed" : "pick");
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
