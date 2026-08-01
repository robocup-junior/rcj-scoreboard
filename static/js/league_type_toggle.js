(() => {
  const select = document.querySelector("select[name='league_type']");
  if (!select) return;

  // Each [data-league-type-<type>-config] panel is shown+enabled only
  // when league_type equals <type>; hidden+disabled otherwise. Panels
  // for league types not present in the DOM are simply skipped.
  const panels = ["soccer", "rescue"]
    .map((type) => ({
      type,
      el: document.querySelector(`[data-league-type-${type}-config]`),
    }))
    .filter((panel) => panel.el);

  const sync = () => {
    for (const { type, el } of panels) {
      const active = select.value === type;
      el.hidden = !active;
      for (const input of el.querySelectorAll("input, select, textarea")) {
        input.disabled = !active;
      }
    }
  };

  select.addEventListener("change", sync);
  sync();
})();
