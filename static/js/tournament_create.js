// Tournament create form: suggest the slug from the name until the user
// edits the slug, and preselect the browser's timezone on a fresh form.
// Server-side validation is unchanged; both are convenience only.
(function () {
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

  const tz = document.querySelector("[data-browser-timezone-default]");
  if (tz) {
    let zone = "";
    try {
      zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch (e) {
      return;
    }
    if ([...tz.options].some((option) => option.value === zone)) tz.value = zone;
  }
})();
