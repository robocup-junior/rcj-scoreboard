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
      wrapper.hidden = wrapper.dataset.stageConfigFor !== selected;
    });
  }

  select.addEventListener("change", sync);
  sync();
})();
