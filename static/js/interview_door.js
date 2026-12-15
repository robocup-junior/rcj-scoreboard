// Keep a long team name or a group interview inside its half of the TV.
(() => {
  function fit() {
    for (const slot of document.querySelectorAll(".door-slot")) {
      slot.style.removeProperty("font-size");
      for (let size = 95; size >= 35 && slot.scrollHeight > slot.clientHeight; size -= 5) {
        slot.style.fontSize = size + "%";
      }
    }
  }

  window.addEventListener("resize", fit);
  document.fonts.ready.then(fit);
  fit();
})();
