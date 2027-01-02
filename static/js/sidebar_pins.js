// A saved key never supplies a URL or markup. Only copy controls that the server
// rendered for this account, so renamed stages follow their names and lost access hides a pin.
(function () {
  const panel = document.getElementById("nav-pinned");
  if (!panel) return;
  const list = panel.querySelector("[data-pin-list]");
  const entries = new Map();
  let pins = JSON.parse(document.getElementById("nav-pin-keys").textContent);
  function busy(value) {
    document.querySelectorAll(".side-pin").forEach(button => {
      button.setAttribute("aria-disabled", String(value));
    });
  }

  function star(entry) {
    const button = document.createElement("button");
    button.className = "side-pin";
    button.type = "button";
    button.addEventListener("click", async function () {
      if (button.getAttribute("aria-disabled") === "true") return;
      busy(true);
      const reply = await window.rcj.api.post(panel.dataset.url, {
        key: entry.key, pinned: !pins.includes(entry.key)
      });
      busy(false);
      if (!reply.ok) {
        window.rcj.toast(reply.message || "Could not save your shortcuts.", { level: "error" });
        return;
      }
      const fromList = list.contains(button);
      pins = reply.body.pins;
      render();
      if (fromList) {
        const target = list.querySelector(".side-pin") || entry.button;
        if (target.offsetParent) target.focus();
        else entry.source.closest("[data-nav-node]").querySelector(".side-toggle")?.focus();
      }
    });
    return button;
  }

  function update(button, label, pinned) {
    button.textContent = pinned ? "★" : "☆";
    button.title = (pinned ? "Unpin " : "Pin ") + label;
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-pressed", String(pinned));
  }

  function row(control, button) {
    const wrap = document.createElement("div");
    wrap.className = "side-pin-row";
    if (control.classList.contains("side-tool")) wrap.classList.add("side-pin-tool");
    control.before(wrap);
    wrap.append(control, button);
    return wrap;
  }

  function render() {
    list.replaceChildren();
    for (const entry of entries.values()) {
      if (entry.button) update(entry.button, entry.label, pins.includes(entry.key));
    }
    for (const key of pins) {
      const entry = entries.get(key);
      if (!entry) continue;
      const copy = entry.source.cloneNode(true);
      if (copy.matches("a")) {
        copy.className = "side-item" + (copy.classList.contains("active") ? " active" : "");
        copy.textContent = entry.label;
      }
      list.append(copy);
      if (panel.dataset.url) {
        const button = star(entry);
        update(button, entry.label, true);
        row(copy, button);
      }
    }
    panel.hidden = !list.childElementCount;
  }

  function adopt(sources) {
    for (const source of sources) {
      const head = source.closest(".side-fold-head, .side-league-head, .side-group-head");
      const key = source.dataset.pinKey || head?.parentElement.dataset.navNode || source.getAttribute("href") || "wizard";
      if (entries.has(key)) continue;
      const label = source.cloneNode(true);
      label.querySelectorAll(".icon, .count, .dot, .side-badge").forEach(el => el.remove());
      const entry = { key, source, label: (source.dataset.pinPrefix || "") + label.textContent.trim() };
      entries.set(key, entry);
      if (!panel.dataset.url) continue;
      entry.button = star(entry);
      if (head) source.after(entry.button);
      else row(source, entry.button);
    }
    render();
  }
  adopt(document.querySelectorAll("#app-sidebar [data-nav-node] :is(a, form.side-form)"));
  // nav.js drew a league again after a save in place: its links are new elements without stars.
  document.addEventListener("nav:redrawn", function (e) {
    for (const [key, entry] of entries) {
      if (!entry.source.isConnected) entries.delete(key);
    }
    adopt(e.detail.root.querySelectorAll("a"));
  });
})();
