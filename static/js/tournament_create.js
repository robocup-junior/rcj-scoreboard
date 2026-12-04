// Tournament create, organizer request and CatiGoal import forms: suggest the slug from the
// name until the user edits the slug, preselect the browser's timezone on a fresh form, and list
// the regions of that timezone first. Server-side validation is unchanged; all three are
// convenience only.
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
  const json = (id) => {
    const el = document.getElementById(id);
    return el ? JSON.parse(el.textContent) : null;
  };
  // The lists are PickLists (radios). picklist.js may or may not have set a list up yet
  // (script order), so edit the rows in the DOM and tell the list if it is already running.
  const radio = (name, value) =>
    [...document.querySelectorAll(`input[type=radio][name="${name}"]`)].find((r) => r.value === value);
  const refresh = (input) => {
    const root = input && input.closest("[data-picklist]");
    if (root && root.picklist) root.picklist.refresh();
  };

  // Present only on a fresh form (a re-render keeps the zone the user picked). Browsers may
  // report a legacy name (Asia/Calcutta) that the list lacks; the server sends its canonical
  // name (Asia/Kolkata) in the aliases.
  const aliases = json("timezone-aliases");
  if (aliases) {
    const pick = radio("timezone", zone) || radio("timezone", aliases[zone]);
    if (pick) {
      pick.checked = true;
      refresh(pick);
    }
  }

  // List the regions of the browser's zone first, in their usual order. No row is dropped and
  // the picked one stays checked; without a match (or without JS) the list is as rendered.
  const slugs = (json("region-timezones") || {})[zone] || [];
  const rows = [...document.querySelectorAll('input[type=radio][name="region"]')]
    .filter((r) => r.value !== "")
    .map((r) => r.closest("[data-pl-row]"));
  const suggested = rows.filter((row) => slugs.includes(row.querySelector("input").value));
  if (suggested.length > 0 && suggested.length < rows.length) {
    rows[0].parentElement.prepend(...suggested);
    refresh(rows[0].querySelector("input"));
  }
})();
