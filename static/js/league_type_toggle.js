(() => {
  // league_type is a pick list (radio rows); on the edit page it may be locked (disabled).
  if (!document.querySelector("input[name='league_type']")) return;
  const value = () => (document.querySelector("input[name='league_type']:checked") || {}).value || "";

  // Each [data-league-type-<type>-config] panel is shown+enabled only
  // when league_type equals <type>; hidden+disabled otherwise. Panels
  // for league types not present in the DOM are simply skipped. A type may have several
  // panels (Soccer: the Hours block's Grid start and the soccer settings; on Add league each
  // type also has its "Start from" list). Nothing picked yet shows none of them.
  const panels = ["soccer", "rescue", "onstage"]
    .flatMap((type) =>
      Array.from(document.querySelectorAll(`[data-league-type-${type}-config]`)).map((el) => ({ type, el })),
    );

  const sync = () => {
    const current = value();
    for (const { type, el } of panels) {
      const active = current === type;
      el.hidden = !active;
      for (const input of el.querySelectorAll("input, select, textarea")) {
        input.disabled = !active;
      }
    }
  };

  document.addEventListener("change", (e) => { if (e.target && e.target.name === "league_type") sync(); });
  sync();
})();
