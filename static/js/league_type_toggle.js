(() => {
  const select = document.querySelector("select[name='league_type']");
  if (!select) return;

  // Each [data-league-type-<type>-config] panel is shown+enabled only
  // when league_type equals <type>; hidden+disabled otherwise. Panels
  // for league types not present in the DOM are simply skipped. A type may have several
  // panels (Soccer: the Hours block's Grid start and the soccer settings).
  const panels = ["soccer", "rescue"]
    .flatMap((type) =>
      Array.from(document.querySelectorAll(`[data-league-type-${type}-config]`)).map((el) => ({ type, el })),
    );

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
