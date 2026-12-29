// The dietary requirements list and the text box under it (core/forms/dietary.py) say the same:
// a tick puts its name into the box, and a name typed or taken out there sets its tick. Other
// entries of the box are the volunteer's own and stay.
(() => {
  const fold = (text) => text.trim().toLowerCase();

  function setUp(text) {
    // The preview on the Form tab has no form around the fields.
    const list = (text.form || document)
      .querySelector('[data-picklist] input[name$="dietary"]')
      ?.closest("[data-picklist]");
    if (!list) return;
    const boxes = [...list.querySelectorAll('input[name$="dietary"]')];
    const nameOf = (box) => box.labels[0].textContent.trim().replace(/\s+/g, " ");
    const values = new Map(boxes.map((box) => [fold(nameOf(box)), box.value]));
    const entries = () => text.value.split(/[,\n]/).map((entry) => entry.trim()).filter(Boolean);

    list.addEventListener("picklist:change", () => {
      const own = entries().filter((entry) => !values.has(fold(entry)));
      text.value = [...boxes.filter((box) => box.checked).map(nameOf), ...own].join(", ");
    });
    text.addEventListener("change", () => {
      list.picklist.set(entries().map((entry) => values.get(fold(entry))).filter(Boolean));
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-dietary-text]").forEach(setUp);
  });
})();
