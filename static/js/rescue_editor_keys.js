/*
 * The keyboard: one key per tool (shown on its button), R to turn, M to mirror, PageUp / PageDown for
 * the floors, Ctrl+Z / Y undo and redo, Ctrl+C / X / V / D copy, cut, paste and duplicate a block,
 * Delete, Esc, the arrows (nudge the selected block, or move the cursor; Shift+arrow on a tile with the
 * wall tool switches that edge), Enter to use the tool on the cursor's tile, + - 0 for the zoom.
 * The clipboard is kept for the browser tab, so a block can be pasted into another map.
 *
 * Browser: window.RCJEditor.keys.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;
  const L = E.line;
  const Sel = E.selection;
  const CLIP = "rcj-map-clipboard";
  const ARROW = { ArrowUp: [0, -1, "north"], ArrowDown: [0, 1, "south"], ArrowLeft: [-1, 0, "west"], ArrowRight: [1, 0, "east"] };

  function readClip() {
    try {
      return JSON.parse(root.sessionStorage.getItem(CLIP));
    } catch (e) {
      return null;
    }
  }

  function writeClip(clip) {
    try {
      root.sessionStorage.setItem(CLIP, JSON.stringify(clip));
    } catch (e) { /* the browser keeps no clipboard: the block is still in this page's memory */ }
    return clip;
  }

  function typing(target) {
    return !!target && (/^(input|textarea)$/i.test(target.tagName) || target.isContentEditable || !!target.closest("[data-picklist]"));
  }

  function attach(ed, view, page) {
    const keyTools = {};
    Object.keys(E.tools.TOOLS).forEach((id) => { keyTools[E.tools.TOOLS[id].key] = id; });
    let memory = null;

    function region() {
      const s = ed.selection;
      return s && s.kind === "region" && s.z === ed.floor ? Sel.rectOf(s) : null;
    }

    function cursorTile() {
      if (view.cursor && view.cursor[2] === ed.floor) return view.cursor;
      const r = region();
      if (r) return [r.x0, r.y0, ed.floor];
      return [0, 0, ed.floor];
    }

    function moveCursor(dx, dy) {
      const c = cursorTile();
      let x = Math.max(0, Math.min(ed.doc.size.width - 1, c[0] + dx));
      let y = Math.max(0, Math.min(ed.doc.size.length - 1, c[1] + dy));
      view.cursor = [x, y, ed.floor];
      view.drawInteraction();
      ed.say("Tile " + (x + 1) + ", " + (y + 1) + (D.isHole(ed.doc, x, y) ? " (taken out of the map)" : ""));
    }

    function copy(cut) {
      const r = region();
      if (!r) {
        ed.say("Select a block of tiles first (the Select tool).", true);
        return;
      }
      memory = writeClip(Sel.collect(ed.doc, r));
      if (cut) ed.edit("cut", (d) => Sel.wipe(d, r));
      else ed.say("Copied " + (r.x1 - r.x0 + 1) + " × " + (r.y1 - r.y0 + 1) + " tiles.");
    }

    function pasteAt(clip, x, y) {
      let rect = null;
      if (ed.edit("paste", (d) => { rect = Sel.put(d, clip, x, y, ed.floor, false); })) {
        ed.select({ kind: "region", z: rect.z, x0: rect.x0, y0: rect.y0, x1: rect.x1, y1: rect.y1 });
        ed.setTool("select");
      }
    }

    function paste() {
      const clip = memory || readClip();
      if (!clip) {
        ed.say("Nothing copied yet.", true);
        return;
      }
      const hover = ed.hoverNow && ed.hoverNow();
      const at = hover && hover.tile ? hover.tile : cursorTile();
      pasteAt(clip, Math.min(at[0], Math.max(0, ed.doc.size.width - clip.w)), Math.min(at[1], Math.max(0, ed.doc.size.length - clip.h)));
    }

    function duplicate() {
      const r = region();
      if (!r) {
        ed.say("Select a block of tiles first.", true);
        return;
      }
      const clip = Sel.collect(ed.doc, r);
      const w = r.x1 - r.x0 + 1;
      const h = r.y1 - r.y0 + 1;
      const spots = [[r.x0 + w, r.y0], [r.x0, r.y0 + h], [r.x0 - w, r.y0], [r.x0, r.y0 - h], [r.x0 + 1, r.y0 + 1]];
      const spot = spots.find(([x, y]) => x >= 0 && y >= 0 && x + w <= ed.doc.size.width && y + h <= ed.doc.size.length);
      if (!spot) {
        ed.say("There is no room beside the block for a copy.", true);
        return;
      }
      pasteAt(clip, spot[0], spot[1]);
    }

    function remove() {
      const s = ed.selection;
      if (!s) return;
      if (s.kind === "element") {
        ed.edit("delete", (d) => { d.elements = d.elements.filter((e) => e.id !== s.id); });
        ed.select(null);
      } else if (s.kind === "region") {
        const r = Sel.rectOf(s);
        ed.edit("delete", (d) => Sel.wipe(d, r));
      }
    }

    function nudge(dx, dy) {
      const r = region();
      if (!r) return false;
      let moved = null;
      if (ed.edit("nudge", (d) => { moved = Sel.move(d, r, dx, dy); })) {
        ed.select({ kind: "region", z: moved.z, x0: moved.x0, y0: moved.y0, x1: moved.x1, y1: moved.y1 });
      }
      return true;
    }

    // Turn the selected element to the next free wall or corner, or the selected Line tile a quarter.
    function turn(step) {
      const s = ed.selection;
      if (s && s.kind === "element") {
        const element = ed.element(s.id);
        const type = element && ed.type(element.type);
        const k = type && D.whereKey(type);
        if (!k) return false;
        const list = k === "wall" ? D.SIDES : D.CORNERS;
        const free = list.filter((w) => w === element[k] || !D.elementsOn(ed.doc, element.tile).some((e) => e[k] === w));
        const next = free[(free.indexOf(element[k]) + step + free.length) % free.length];
        ed.edit("turn", (d) => P.setDirection(d, element.id, next));
        return true;
      }
      const r = region();
      if (ed.doc.league === "line" && r && r.x0 === r.x1 && r.y0 === r.y1) {
        ed.edit("turn", (d) => L.rotateTile(d, [r.x0, r.y0, ed.floor], step));
        return true;
      }
      return false;
    }

    function mirror() {
      const r = region();
      if (ed.doc.league !== "line" || !r || r.x0 !== r.x1 || r.y0 !== r.y1) return false;
      ed.edit("mirror", (d) => L.mirrorTile(d, [r.x0, r.y0, ed.floor]));
      return true;
    }

    // Enter: use the tool on the cursor's tile (the keyboard's click).
    function enter(ev) {
      const c = cursorTile();
      const tile = [c[0], c[1], ed.floor];
      if (!D.inside(ed.doc, ...tile)) return;
      const T = E.tools;
      switch (ed.tool) {
        case "select": ed.select({ kind: "region", z: ed.floor, x0: tile[0], y0: tile[1], x1: tile[0], y1: tile[1] }); break;
        case "element": {
          const t = ed.type(ed.armed);
          if (!t) { ed.say("Pick a type in the list first.", true); break; }
          let id = null;
          const where = t.placement === "wall" ? D.SIDES[0] : t.placement === "corner" ? D.CORNERS[0] : null;
          const free = where && (t.placement === "wall" ? D.SIDES : D.CORNERS).find((w) => !D.elementsOn(ed.doc, tile).some((e) => D.whereOf(e) === w));
          if (ev.shiftKey) ed.edit("remove", (d) => T.removeAt(d, t.id, tile, free ? null : where));
          else if (ed.edit("place", (d) => { id = T.placeAt(ed, d, t.id, tile, free || where).id; })) ed.select({ kind: "element", id });
          break;
        }
        case "fill": {
          const t = ed.type(ed.armed);
          if (!t || t.placement !== "fill") { ed.say("Pick a tile type in the list first.", true); break; }
          const has = ed.doc.elements.some((e) => e.type === t.id && e.tile.join() === tile.join());
          ed.edit("fill", (d) => {
            if (t.id === D.START) return d.league === "line" ? L.setStart(d, tile) : P.setStart(d, tile);
            return has ? T.removeAt(d, t.id, tile, null) : T.placeAt(ed, d, t.id, tile, null);
          });
          break;
        }
        case "tile":
          if (!ed.armedDesign) { ed.say("Pick a design in the list first.", true); break; }
          ed.edit("tile", (d) => {
            const found = L.tileAt(d, tile);
            if (found && found.design === ed.armedDesign) L.rotateTile(d, tile, 1);
            else L.placeTile(d, ed.env.palette, ed.armedDesign, tile);
          });
          break;
        case "shape": ed.edit("shape", (d) => P.setHole(d, tile[0], tile[1], !D.isHole(d, tile[0], tile[1]))); break;
        case "eraser": {
          const types = ed.types();
          ed.edit("erase", (d) => {
            const here = D.elementsOn(d, tile);
            const victim = here.filter((e) => types[e.type].placement !== "fill").pop() || here.pop();
            if (victim) d.elements.splice(d.elements.indexOf(victim), 1);
            else if (d.league === "line" && L.tileAt(d, tile)) L.removeTile(d, tile);
          });
          break;
        }
        default:
      }
    }

    function wallKey(side) {
      const c = cursorTile();
      const tile = [c[0], c[1], ed.floor];
      ed.edit("wall", (d) => {
        if (D.isHole(d, tile[0], tile[1])) return;
        E.tools.setWall(d, tile, side, !P.hasWall(d, tile[0], tile[1], tile[2], side));
      });
    }

    document.addEventListener("keydown", (ev) => {
      if (ev.defaultPrevented || ev.isComposing) return;
      if (!page.contains(ev.target) && ev.target !== document.body) return;
      const inField = typing(ev.target);
      const mod = ev.ctrlKey || ev.metaKey;
      if (ev.key === " " && !inField && ev.target.tagName !== "BUTTON") {
        ed.space(true);
        ev.preventDefault();
        return;
      }
      if (mod && !ev.altKey) {
        const k = ev.key.toLowerCase();
        if (inField) return;
        if (k === "z") { ev.preventDefault(); if (ev.shiftKey) ed.redo(); else ed.undo(); }
        else if (k === "y") { ev.preventDefault(); ed.redo(); }
        else if (k === "c" && !(root.getSelection() && String(root.getSelection()))) { ev.preventDefault(); copy(false); }
        else if (k === "x") { ev.preventDefault(); copy(true); }
        else if (k === "v") { ev.preventDefault(); paste(); }
        else if (k === "d") { ev.preventDefault(); duplicate(); }
        return;
      }
      if (inField) return;
      if (ev.key === "Escape") {
        if (ed.gesturing && ed.gesturing()) ed.cancel();
        ed.select(null);
        ed.armed = null;
        ed.armedDesign = null;
        view.cursor = null;
        ed.emit("tool");
        return;
      }
      if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); remove(); return; }
      if (ev.key === "PageUp") { ev.preventDefault(); ed.setFloor(ed.floor + 1); return; }
      if (ev.key === "PageDown") { ev.preventDefault(); ed.setFloor(ed.floor - 1); return; }
      if (ARROW[ev.key] && ev.target.closest && ev.target.closest(".med-stage")) {
        const [dx, dy, side] = ARROW[ev.key];
        ev.preventDefault();
        if (ev.shiftKey && ed.tool === "wall") wallKey(side);
        else if (!nudge(dx, dy)) moveCursor(dx, dy);
        return;
      }
      if (ev.key === "Enter" && ev.target.closest && ev.target.closest(".med-stage")) { ev.preventDefault(); enter(ev); return; }
      if (ev.key === "+" || ev.key === "=") { view.zoomBy(1.25); return; }
      if (ev.key === "-" || ev.key === "_") { view.zoomBy(0.8); return; }
      if (ev.key === "0") { view.fit(); return; }
      const k = ev.key.toLowerCase();
      if (k === "r") { if (turn(ev.shiftKey ? -1 : 1)) ev.preventDefault(); return; }
      if (k === "m") { if (mirror()) ev.preventDefault(); return; }
      if (keyTools[k] && !ev.altKey) {
        const id = keyTools[k];
        if (id === "tile" && ed.doc.league !== "line") return;
        ev.preventDefault();
        ed.setTool(id);
        return;
      }
      if (/^[1-9]$/.test(ev.key)) pickNumbered(Number(ev.key) - 1);
    });

    document.addEventListener("keyup", (ev) => { if (ev.key === " ") ed.space(false); });
    window.addEventListener("blur", () => ed.space(false));

    // 1 to 9 arm the n-th chip of the palette that belongs to the current tool.
    function pickNumbered(n) {
      const chips = page.querySelectorAll(ed.tool === "tile" ? ".med-palette [data-design]" : ".med-palette [data-arm]");
      if (chips[n]) chips[n].click();
    }

    ed.keys = { copy, paste, duplicate, remove, nudge, turn, mirror, readClip };
  }

  E.keys = { attach, readClip };
})(this);
