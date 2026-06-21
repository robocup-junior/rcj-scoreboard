// Stage form: show only the type-specific config field that matches the
// currently selected stage type.
//
// The <select> carrying stage types is marked data-stage-type-select.
// Each config field is wrapped in an element marked
// data-stage-config-for="<stage_type>". On load and on every change we
// hide every wrapper whose stage type does not match the selection.
//
// Progressive enhancement: with JS disabled all wrappers stay visible.
// The form's clean() only requires the field matching the chosen stage
// type and ignores the others, so submission is correct either way.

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
      // Disable the inputs in hidden wrappers so a stale value is not
      // submitted and validated against a stage type it doesn't apply to.
      // (The form also drops unselected config fields server-side.)
      wrapper.querySelectorAll("input, select").forEach((el) => {
        el.disabled = !matches;
      });
    });
  }

  select.addEventListener("change", sync);
  sync();
})();
