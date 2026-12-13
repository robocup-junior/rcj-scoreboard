// A line of the venue screen too long for its place slides sideways to its end and back, by
// itself: no one at a TV can open a name cut off with "…". Measured once the fonts are in,
// as they set the widths; the screen reloads on every page, so it measures once.
(() => {
  "use strict";

  const SPEED = 60; // pixels a second
  const MOVING = 0.6; // share of the cycle spent moving (venue_screen.css @keyframes venue-marquee)

  function slide() {
    for (const line of document.querySelectorAll(".venue h1, .venue h2, .venue li > *")) {
      const overflow = line.scrollWidth - line.clientWidth;
      if (overflow <= 1) continue;
      const text = document.createElement("span");
      text.className = "marquee";
      text.append(...line.childNodes);
      line.append(text);
      line.classList.add("scrolls");
      line.style.setProperty("--marquee-shift", `${-overflow}px`);
      line.style.setProperty("--marquee-time", `${Math.max(4, overflow / SPEED / MOVING)}s`);
    }
  }

  document.fonts.ready.then(slide);
})();
