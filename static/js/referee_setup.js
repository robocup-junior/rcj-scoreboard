/* Keep optional first-window fields available without JavaScript. */
(() => {
  const section = document.querySelector("[data-referee-availability]");
  if (!section) return;
  const toggle = section.querySelector("[name=add_initial_availability]");
  const fields = section.querySelector("[data-availability-fields]");
  if (!toggle || !fields) return;
  toggle.setAttribute("aria-controls", fields.id);
  const sync = () => {
    fields.hidden = !toggle.checked;
    toggle.setAttribute("aria-expanded", String(toggle.checked));
    for (const input of fields.querySelectorAll("input")) {
      input.disabled = !toggle.checked;
    }
  };
  toggle.addEventListener("change", sync);
  sync();
})();
