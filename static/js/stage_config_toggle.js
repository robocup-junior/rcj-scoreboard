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

  select.addEventListener("change", sync);
  sync();
})();
