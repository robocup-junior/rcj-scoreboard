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
      wrapper.querySelectorAll("input, select").forEach((el) => { el.disabled = !matches; });
    });
  }

  // Swap the suggested name ([data-stage-name-defaults]) with the type, but
  // only while the name is blank or still one of the suggestions.
  const nameInput = document.querySelector("[data-stage-name-defaults]");
  const defaults = nameInput ? JSON.parse(nameInput.dataset.stageNameDefaults) : {};
  const suggestions = Object.values(defaults);

  function syncName() {
    const value = nameInput.value.trim();
    if ((value === "" || suggestions.includes(value)) && defaults[select.value]) {
      nameInput.value = defaults[select.value];
    }
  }

  select.addEventListener("change", sync);
  if (nameInput) select.addEventListener("change", syncName);
  sync();
})();
