(function () {
  "use strict";
  const root = document.querySelector("[data-rescue-schedule]");
  if (!root) return;
  const hasMaps = root.dataset.hasMaps === "true";
  const form = root.querySelector("[data-generator-form]");
  const pickers = Array.from(root.querySelectorAll("[data-schedule-picker]"));
  let daysEdited = !!root.querySelector("[data-error-summary]");
  const selected = (name) => form ? form.querySelectorAll(`[name="${name}"]:checked`).length : 0;
  function updateChoices(autoDays) {
    pickers.forEach((picker) => {
      const boxes = Array.from(picker.querySelectorAll('input[type="checkbox"]'));
      const count = picker.querySelector("[data-selected-count]");
      const label = `${boxes.filter((box) => box.checked).length} of ${boxes.length} selected`;
      if (count.textContent !== label) count.textContent = label;
    });
    if (!form) return;
    const teams = selected("teams"), rounds = selected("rounds"), fields = selected("fields_");
    const summary = root.querySelector("[data-selection-summary]");
    summary.textContent = teams && rounds ? `${teams} team${teams === 1 ? "" : "s"} × ${rounds} round${rounds === 1 ? "" : "s"} = ${teams * rounds} runs to preview.` : "Choose teams and rounds to see how many runs will be created.";
    const days = form.elements.days;
    if (fields && rounds && rounds % fields === 0) {
      const expected = rounds / fields;
      if (autoDays && !daysEdited) days.value = expected;
      root.querySelector("[data-days-help]").textContent = `${rounds} round${rounds === 1 ? "" : "s"} ÷ ${fields} field${fields === 1 ? "" : "s"} = ${expected} day${expected === 1 ? "" : "s"}.`;
    } else root.querySelector("[data-days-help]").textContent = "Select a number of rounds divisible by the number of fields. Days = rounds ÷ fields.";
  }
  pickers.forEach((picker) => {
    picker.addEventListener("change", () => updateChoices(true));
    picker.querySelectorAll("[data-select]").forEach((button) => button.addEventListener("click", () => {
      picker.querySelectorAll('input[type="checkbox"]').forEach((box) => { box.checked = button.dataset.select === "all"; });
      updateChoices(true);
    }));
  });
  if (form) {
    form.elements.days.addEventListener("input", () => { daysEdited = true; });
    [["days", "rescue-days-help"], ["schedule_mode", "rescue-mode-help"]].forEach(([name, id]) => {
      const input = form.elements[name];
      input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), id].filter(Boolean).join(" "));
    });
    const mode = form.elements.schedule_mode;
    Array.from(mode.options).forEach((option) => { option.textContent = option.value === "fixedMap" ? "Fixed map" : "Scrambled"; });
    function modeHelp() {
      const help = root.querySelector("[data-mode-help]");
      if (!hasMaps) {
        help.textContent = mode.value === "fixedMap"
          ? "Simulation uses no maps. Each round shares one normalization group across every field."
          : "Simulation uses no maps. Normalization groups follow the fields and change between days.";
        return;
      }
      help.textContent = mode.value === "fixedMap"
        ? "Each round uses the same map across all fields. The map changes for the next round."
        : "Teams rotate across fields so each team plays every selected map once.";
    }
    mode.addEventListener("change", modeHelp); modeHelp();
  }
  updateChoices(false);
  const preview = root.querySelector(".rescue-preview");
  if (preview) {
    const formatter = new Intl.DateTimeFormat(undefined, { timeZone: root.dataset.timeZone, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    let invalid = !!preview.querySelector("[data-map-unavailable]");
    preview.querySelectorAll("[data-preview-time]").forEach((el) => {
      const date = new Date(el.dateTime);
      if (Number.isNaN(date.valueOf())) { invalid = true; return; }
      el.textContent = formatter.format(date);
      const parts = new Intl.DateTimeFormat("en-CA", { timeZone: root.dataset.timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(date);
      const get = (type) => parts.find((part) => part.type === type).value;
      const localDay = `${get("year")}-${get("month")}-${get("day")}`;
      if (localDay < root.dataset.startDate || localDay > root.dataset.endDate) invalid = true;
    });
    if (invalid) {
      const problem = preview.querySelector("[data-preview-problem]"); problem.hidden = false;
      problem.textContent = "This preview uses an unavailable map or a time outside the tournament dates. Update preparation and generate a new preview.";
      preview.querySelector("[data-save-preview]").disabled = true;
    }
  }
  root.querySelectorAll("[data-error-summary] a[href^='#']").forEach((link) => link.addEventListener("click", () => {
    const target = document.getElementById(link.getAttribute("href").slice(1));
    if (target) { const input = target.matches("input,select,textarea") ? target : target.querySelector("input,select,textarea"); if (input) input.focus(); }
  }));
})();
