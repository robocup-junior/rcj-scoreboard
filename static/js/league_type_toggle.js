(() => {
  const select = document.querySelector("select[name='league_type']");
  const soccerConfig = document.querySelector("[data-league-type-soccer-config]");
  if (!select || !soccerConfig) return;

  const inputs = Array.from(soccerConfig.querySelectorAll("input, select, textarea"));
  const sync = () => {
    const isSoccer = select.value === "soccer";
    soccerConfig.hidden = !isSoccer;
    for (const input of inputs) {
      input.disabled = !isSoccer;
    }
  };

  select.addEventListener("change", sync);
  sync();
})();
