// The configuration form's live preview (templates/screens/config_form.html): the frame shows
// the ad hoc screen link built from the form's values (keys of core.calendar.screen_setting),
// at the picked shape's real size, scaled to fit the page.
(() => {
  "use strict";

  const root = document.querySelector("[data-screen-preview]");
  if (!root) return;
  const form = document.getElementById(root.dataset.form);
  const pick = root.querySelector("[data-preview-as]");
  const box = root.querySelector("[data-preview-box]");
  const frame = box.querySelector("iframe");
  const open = root.querySelector("[data-preview-open]");
  const PIXELS = { landscape: [1920, 1080], portrait: [1080, 1920] };
  let timer;

  const value = (name) => form.elements[name]?.value ?? "";
  const flag = (name) => (form.elements[name]?.checked ? "1" : "0");
  const ticked = (name) =>
    [...form.querySelectorAll(`input[name="${name}"]:checked`)];

  function shape() {
    const picked = pick.querySelector('input[name="preview_as"]:checked');
    const [size, orient] = (picked ? picked.value : "42:landscape").split(":");
    return { size, orient, pixels: PIXELS[orient] || PIXELS.landscape };
  }

  function url() {
    const { size, orient } = shape();
    const query = new URLSearchParams({
      leagues: ticked("leagues").map((box) => box.dataset.abbrev).filter(Boolean).join(","),
      mode: value("mode"),
      show: ticked("panels").map((box) => box.value).join(","),
      now: flag("now_mark"),
      every: value("seconds"),
      next: value("per_location"),
      results: value("results_per_location"),
      top: value("standings_top"),
      qr: flag("qr"),
      lang: value("language"),
      size,
      orient,
      preview: "1",
    });
    return `${root.dataset.base}?${query}`;
  }

  function fit() {
    const [width, height] = shape().pixels;
    const room = Math.min(root.clientWidth / width, (window.innerHeight * 0.7) / height);
    const scale = Math.min(room, 1);
    frame.width = width;
    frame.height = height;
    frame.style.transform = `scale(${scale})`;
    box.style.width = `${Math.round(width * scale)}px`; // not translated
    box.style.height = `${Math.round(height * scale)}px`; // not translated
  }

  function refresh() {
    const next = url();
    if (frame.getAttribute("src") !== next) frame.setAttribute("src", next);
    if (open) open.href = next;
    fit();
  }

  function later() {
    clearTimeout(timer);
    timer = setTimeout(refresh, 400);
  }

  form.addEventListener("input", later);
  form.addEventListener("change", later);
  form.addEventListener("picklist:change", later);
  pick.addEventListener("change", (event) => {
    event.stopPropagation();
    refresh();
  });
  pick.addEventListener("picklist:change", (event) => {
    event.stopPropagation();
    refresh();
  });
  window.addEventListener("resize", fit);
  refresh();
})();
