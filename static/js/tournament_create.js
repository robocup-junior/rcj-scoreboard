// Tournament create and CatiGoal import forms: suggest the slug from the name until the user
// edits the slug, preselect the browser's timezone on a fresh form, and list
// the regions of that timezone first. Server-side validation is unchanged;
// all three are convenience only.
(function () {
  function browserTimezone() {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch (e) {
      return "";
    }
  }

  // Mirrors django.utils.text.slugify.
  function slugify(value) {
    return value
      .normalize("NFKD")
      .replace(/[^\x00-\x7F]/g, "")
      .toLowerCase()
      .replace(/[^\w\s-]/g, "")
      .replace(/[-\s]+/g, "-")
      .replace(/^[-_]+|[-_]+$/g, "");
  }

  const slug = document.querySelector("[data-slugify-from]");
  const name = slug && slug.form.elements[slug.dataset.slugifyFrom];
  if (name) {
    // Keep following the name only while the slug is empty or still the
    // suggestion (e.g. after a re-render); a hand-edited slug is left alone.
    // Trimmed to the input's maxlength so a long name still submits.
    const suggest = () => {
      const limit = slug.maxLength > 0 ? slug.maxLength : undefined;
      return slugify(name.value).slice(0, limit).replace(/[-_]+$/, "");
    };
    let follow = slug.value === "" || slug.value === suggest();
    name.addEventListener("input", () => {
      if (follow) slug.value = suggest();
    });
    slug.addEventListener("input", () => { follow = slug.value === ""; });
  }

  const zone = browserTimezone();
  const tz = document.querySelector("[data-browser-timezone-default]");
  if (tz) {
    // Browsers may report a legacy name (Asia/Calcutta) that the list lacks; the
    // server sends its canonical name (Asia/Kolkata) in data-timezone-aliases.
    let aliases = {};
    try {
      aliases = JSON.parse(tz.dataset.timezoneAliases || "{}");
    } catch (e) {}
    const has = (value) => [...tz.options].some((option) => option.value === value);
    const choice = has(zone) ? zone : aliases[zone];
    if (choice && has(choice)) tz.value = choice;
  }

  // Move the matching regions into a "Suggested" group above the others, in
  // their usual order. No option is dropped and the choice is kept; without a
  // match (or without JS) the list stays as rendered.
  const region = document.querySelector("[data-region-timezones]");
  if (region) {
    const slugs = JSON.parse(region.dataset.regionTimezones)[zone] || [];
    const options = [...region.options].filter((option) => option.value !== "");
    const suggested = options.filter((option) => slugs.includes(option.value));
    if (suggested.length > 0 && suggested.length < options.length) {
      const group = (label, items) => {
        const optgroup = document.createElement("optgroup");
        optgroup.label = label;
        optgroup.append(...items);
        return optgroup;
      };
      const chosen = region.value;
      region.append(
        group("Suggested for your time zone", suggested),
        group("Other regions", options.filter((option) => !suggested.includes(option))),
      );
      region.value = chosen;
    }
  }
})();
