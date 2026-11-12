// Stage form: show only the config field wrapper ([data-stage-config-for])
// matching the selected stage type ([data-stage-type-select]). Inputs in
// hidden wrappers are disabled so stale values are not submitted.
(function () {
  const select = document.querySelector("[data-stage-type-select]");
  if (!select) return;
  const wrappers = document.querySelectorAll("[data-stage-config-for]");
  if (!wrappers.length) return;

  function sync() {
    const selected = select.value;
    wrappers.forEach((wrapper) => {
      const matches = wrapper.dataset.stageConfigFor === selected;
      wrapper.hidden = !matches;
      wrapper.querySelectorAll("input, select").forEach((el) => {
        if (el.hasAttribute("data-locked")) return; // server-locked (e.g. fixtures exist)
        el.disabled = !matches;
      });
    });
    // The Final with the tick is a final and a small final (the 2 winners and the 2 losers of the
    // semi-finals before it), so the tick is offered for every knockout.
    const size = document.querySelector("[name=se_bracket_size]");
    const row = document.querySelector("[data-third-place-row]");
    if (size && row) {
      // A stage that plays one round (value "round:N") never plays a third-place match.
      row.hidden = size.disabled || size.value.startsWith("round:");
      // The checkbox means something else in a page playoff: the play-off loser's match.
      const help = row.querySelector(".form-text");
      if (help) {
        if (!("defaultHelp" in row.dataset)) row.dataset.defaultHelp = help.textContent;
        help.textContent =
          size.value === "page_playoff" ? row.dataset.pagePlayoffHelp : row.dataset.defaultHelp;
      }
    }
  }

  // Swap the suggested name ([data-stage-name-defaults]) with the type, but
  // only until the host types in the name field, and only while it is blank or
  // still one of the suggestions (a re-rendered form keeps the submitted name).
  const nameInput = document.querySelector("[data-stage-name-defaults]");
  const defaults = nameInput ? JSON.parse(nameInput.dataset.stageNameDefaults) : {};
  const suggestions = Object.values(defaults);
  let nameTyped = false;

  function syncName() {
    const value = nameInput.value.trim();
    if (nameTyped || !defaults[select.value]) return;
    if (value === "" || suggestions.includes(value)) nameInput.value = defaults[select.value];
  }

  select.addEventListener("change", sync);
  const sizeSelect = document.querySelector("[name=se_bracket_size]");
  if (sizeSelect) sizeSelect.addEventListener("change", sync);
  if (nameInput) {
    nameInput.addEventListener("input", () => { nameTyped = true; });
    select.addEventListener("change", syncName);
  }
  sync();
})();
