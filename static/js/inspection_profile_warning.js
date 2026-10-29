// Inspection profile form: show the "N matches today will need a pre-game inspection" warning
// ([data-pregame-warning]) only while the "Before every game" radio is selected.
(function () {
  const warning = document.querySelector("[data-pregame-warning]");
  const radios = document.querySelectorAll("input[name=mode]");
  if (!warning || !radios.length) return;
  function sync() {
    const picked = document.querySelector("input[name=mode]:checked");
    warning.hidden = !picked || picked.value !== "every_game";
  }
  radios.forEach((radio) => radio.addEventListener("change", sync));
  sync();
})();
