/*
 * The info cards: clicking an element, a tile or a block with the Select tool opens a small card beside
 * it on the map, showing what the inspector panels (rescue_editor_inspector.js) draw. A card is dragged
 * by its title and closed by its x; a click outside the map closes them all. Several element cards can be
 * open to compare; a tile or block card is replaced by the next one. The card of a deleted element
 * closes, a card of another floor waits hidden until that floor is shown again.
 *
 * Browser: window.RCJEditor.cards.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const T = 100; // tile size in world units (rescue_editor_view.js)
  const GAP = 10;
  const Sel = E.selection;

  function mount(ed, stage, panels) {
    const cards = [];
    let top = 5;

    const keyOf = (s) => (s.kind === "element" ? "e:" + s.id : "r:" + s.z + ":" + [s.x0, s.y0, s.x1, s.y1].join(","));

    function targetPanel(c) {
      const s = c.target;
      if (s.kind === "element") {
        const element = ed.element(s.id);
        return element ? panels.elementPanel(element) : null;
      }
      const r = Sel.rectOf(s);
      return r.x0 === r.x1 && r.y0 === r.y1 ? panels.tilePanel([r.x0, r.y0, s.z]) : panels.regionPanel(r);
    }

    function floorOf(s) {
      if (s.kind === "region") return s.z;
      const e = ed.element(s.id);
      return e ? e.tile[2] : ed.floor;
    }

    // Fill the card from what is selected now, keeping the cursor of a box being typed in.
    function refresh(c) {
      const body = targetPanel(c);
      if (!body) return false;
      const focus = document.activeElement && c.node.contains(document.activeElement) ? document.activeElement : null;
      const keep = focus && focus.matches("input") ? { name: focus.getAttribute("aria-label"), at: focus.selectionStart } : null;
      // a picked option or ring colour keeps the keyboard's place
      const picked = focus && ["data-option", "data-ring", "data-colour"].find((a) => focus.hasAttribute(a));
      const button = picked && "[" + picked + '="' + focus.getAttribute(picked) + '"]';
      // a colour swatch shows only while its ring is picked: pick it again after the redraw
      const ring = picked === "data-colour" && c.body.querySelector('.rings-ring[aria-pressed="true"]')?.getAttribute("data-ring");
      const title = body.querySelector(".inspector-title");
      c.title.replaceChildren(title || "");
      c.body.replaceChildren(body);
      c.node.setAttribute("aria-label", title ? title.textContent : "Info");
      if (keep && keep.name) {
        const again = c.body.querySelector('input[aria-label="' + keep.name + '"]');
        if (again) { again.focus(); try { again.setSelectionRange(keep.at, keep.at); } catch (e) { /* a number box has no caret */ } }
      }
      if (ring) c.body.querySelector('.rings-ring[data-ring="' + ring + '"]')?.click();
      if (button) c.body.querySelector(button)?.focus();
      return true;
    }

    function close(c) {
      c.node.remove();
      cards.splice(cards.indexOf(c), 1);
    }

    function closeAll() {
      cards.slice().forEach(close);
    }

    function raise(c) {
      top += 1;
      c.node.style.zIndex = String(top);
    }

    function place(c, s) {
      const v = ed.view;
      const r = s.kind === "element" ? (() => { const e = ed.element(s.id); return { x0: e.tile[0], y0: e.tile[1], x1: e.tile[0], y1: e.tile[1] }; })() : Sel.rectOf(s);
      const right = v.ox + (r.x1 + 1) * T * v.scale;
      const left = v.ox + r.x0 * T * v.scale;
      const y = v.oy + r.y0 * T * v.scale;
      const w = c.node.offsetWidth;
      const h = c.node.offsetHeight;
      let x = right + GAP;
      if (x + w > stage.clientWidth) x = left - GAP - w;
      moveTo(c, x, y, w, h);
    }

    function moveTo(c, x, y, w, h) {
      const width = w || c.node.offsetWidth;
      const height = h || c.node.offsetHeight;
      c.node.style.left = Math.max(0, Math.min(stage.clientWidth - width, x)) + "px";
      c.node.style.top = Math.max(0, Math.min(stage.clientHeight - height, y)) + "px";
    }

    function drag(c, ev) {
      if (ev.button !== 0 || ev.target.closest("button")) return;
      const head = ev.currentTarget;
      const start = { x: ev.clientX, y: ev.clientY, left: c.node.offsetLeft, top: c.node.offsetTop };
      head.setPointerCapture(ev.pointerId);
      const move = (e) => moveTo(c, start.left + e.clientX - start.x, start.top + e.clientY - start.y);
      const up = () => {
        head.removeEventListener("pointermove", move);
        head.removeEventListener("pointerup", up);
        head.removeEventListener("pointercancel", up);
      };
      head.addEventListener("pointermove", move);
      head.addEventListener("pointerup", up);
      head.addEventListener("pointercancel", up);
    }

    function open(s) {
      const key = keyOf(s);
      let c = cards.find((x) => x.key === key);
      if (s.kind === "region") cards.filter((x) => x.target.kind === "region" && x !== c).forEach(close);
      if (c) {
        c.target = s;
        refresh(c);
        raise(c);
        return;
      }
      const node = document.createElement("div");
      node.className = "med-card";
      node.setAttribute("role", "dialog");
      node.dataset.card = s.kind;
      const head = document.createElement("div");
      head.className = "med-card-head";
      const title = document.createElement("div");
      title.className = "med-card-title";
      const x = document.createElement("button");
      x.type = "button";
      x.className = "btn btn-sm med-card-close";
      x.setAttribute("aria-label", "Close");
      x.textContent = "×";
      head.append(title, x);
      const body = document.createElement("div");
      body.className = "med-card-body";
      node.append(head, body);
      c = { key, target: s, node, title, body };
      x.addEventListener("click", () => close(c));
      head.addEventListener("pointerdown", (ev) => { raise(c); drag(c, ev); });
      node.addEventListener("pointerdown", () => raise(c));
      if (!refresh(c)) return;
      cards.push(c);
      stage.appendChild(node);
      raise(c);
      place(c, s);
    }

    ed.on("select", () => {
      ed.why = null;
      const s = ed.selection;
      if (s && ed.tool === "select" && (s.kind === "element" || s.z === ed.floor)) open(s);
      cards.forEach((c) => { if (c.target.kind === "region") refresh(c); });
    });
    const showFloor = () => cards.forEach((c) => { c.node.hidden = floorOf(c.target) !== ed.floor; });
    ed.on("change", () => {
      cards.slice().forEach((c) => { if (!refresh(c)) close(c); });
      showFloor();
    });
    ed.on("floor", showFloor);
    document.addEventListener("pointerdown", (ev) => {
      if (cards.length && !stage.contains(ev.target)) closeAll();
    });

    ed.cards = { closeAll, count: () => cards.length };
  }

  E.cards = { mount };
})(this);
