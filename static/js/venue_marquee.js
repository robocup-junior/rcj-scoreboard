// A line of the venue screen too long for its place slides sideways to its end and back, by
// itself: no one at a TV can open a name cut off with "…". Measured once the fonts are in,
// as they set the widths; the screen loads a new page when its time is up, so it measures once.
(() => {
  "use strict";

  const SPEED = 60; // pixels a second
  // The cycle in venue_screen.css (@keyframes venue-marquee): still to 20%, moving to 80%.
  const MOVING = 0.6;
  const SHOWS_END = 0.9; // halfway through the stop at the end

  // Seconds until the page reloads (the meta refresh), or none on a screen that stays.
  function secondsShown() {
    const refresh = document.querySelector('meta[http-equiv="refresh"]');
    const seconds = refresh && parseFloat(refresh.content);
    return seconds > 0 ? seconds : Infinity;
  }

  function slide() {
    const lines = [...document.querySelectorAll(".venue h1, .venue h2, .venue li > *")];
    // Wrap every line, then read every width, then change: one layout for the whole page. A
    // right-aligned line overflows to the left, which scrollWidth does not count; the
    // wrapper's own width does.
    const texts = lines.map((line) => {
      const text = document.createElement("span");
      text.className = "marquee";
      text.append(...line.childNodes);
      line.append(text);
      return text;
    });
    const overflows = texts.map((text, i) => text.offsetWidth - lines[i].clientWidth);
    // The end has to show before the page turns, if need be faster than SPEED.
    const longest = secondsShown() / SHOWS_END;
    lines.forEach((line, i) => {
      const overflow = overflows[i];
      if (overflow <= 1) {
        line.replaceChildren(...texts[i].childNodes);
        return;
      }
      const seconds = Math.min(longest, Math.max(4, overflow / SPEED / MOVING));
      line.classList.add("scrolls");
      line.style.setProperty("--marquee-shift", `${-overflow}px`);
      line.style.setProperty("--marquee-time", `${seconds}s`);
    });
  }

  function fitDoorSlots() {
    for (const slot of document.querySelectorAll(".door-slot")) {
      slot.style.removeProperty("font-size");
      for (let size = 95; size >= 35 && slot.scrollHeight > slot.clientHeight; size -= 5) {
        slot.style.fontSize = size + "%";
      }
    }
  }

  window.addEventListener("resize", fitDoorSlots);
  document.fonts.ready.then(() => { slide(); fitDoorSlots(); });
  fitDoorSlots();
})();
