/*
 * The tools: what a pointer does on the map. One tool is active (a key each, shown on its button):
 *
 *   S select   click or drag a region; drag a region to move it; click an element to inspect it
 *   H hand     drag to pan (Space-drag and the middle button pan with any tool)
 *   X shape    click a tile to take it out of the map (or back); click the rim to add a row or column,
 *              Shift+click a border tile to remove its row or column
 *   L wall     drag along tile edges to draw walls; Shift = one straight run; a click toggles one edge
 *   E eraser   click or drag to take away walls, elements, fills and Line tiles (a drag keeps to the
 *              kind it started on)
 *   F fill     drag to paint the armed fill type (the Black tile, the Start tile ...)
 *   V element  click to place the armed type; icons on the tile, walls and corners where you point
 *   T tile     (Line) place the armed design; click it again to turn it
 *
 * Every tool edits through the editor's `edit` or `begin` / `live` / `end` (one undo step per gesture)
 * and sets the hover outline of what a click will act on. Keys live in rescue_editor_keys.js.
 *
 * Browser: window.RCJEditor.tools.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;
  const L = E.line;
  const Sel = E.selection;

  const TOOLS = {
    select: { key: "s", label: "Select", hint: "Click a tile or an element to inspect it. Drag over tiles to select a block, then drag the block to move it." },
    hand: { key: "h", label: "Hand", hint: "Drag to move the map. Space-drag does the same with any tool. Wheel or pinch zooms." },
    shape: { key: "x", label: "Shape", hint: "Click a tile to take it out of the map, or back in. Click the + at the border to add a row or column; Shift+click a border tile to remove its row or column." },
    wall: { key: "l", label: "Wall", hint: "Drag along tile edges to draw walls; hold Shift for one straight run. Click an edge to switch it." },
    eraser: { key: "e", label: "Eraser", hint: "Click or drag over a wall, an element, a fill or a tile to take it away; a drag keeps to what it started on." },
    fill: { key: "f", label: "Fill", hint: "Pick a tile type, then drag over tiles to paint them; click a painted tile to take it off." },
    element: { key: "v", label: "Element", hint: "Pick a type, then click: icons go on the tile, victims on the wall nearest to your pointer, corner markers in the nearest corner." },
    tile: { key: "t", label: "Tile", hint: "Pick a design, then click a tile to place it; click it again to turn it a quarter. R turns, M mirrors the selected tile." },
  };
  const DRAG_PX = 4;
  const REACH = 0.28; // how near (in tiles) the pointer must be to an edge to mean it

  function typeOf(ed, id) {
    return ed.types()[id];
  }

  // --- placing, for both leagues -----------------------------------------------------------------

  // Place `typeId` at `tile` (and `where`: a wall or corner), the way the league places it.
  function placeAt(ed, doc, typeId, tile, where) {
    const type = D.typesOf(doc)[typeId];
    if (doc.league === "line") {
      if (typeId === D.FLOOR_CHANGE) {
        if (!L.tileAt(doc, D.spotOf(doc, tile))) throw new D.PlacementError("Place a tile there first.");
        return P.place(doc, typeId, tile, null);
      }
      return L.placeElement(doc, typeId, tile, type && type.placement !== "icon" ? where : undefined);
    }
    return P.place(doc, typeId, tile, where);
  }

  function removeAt(doc, typeId, tile, where) {
    if (doc.league === "line") L.removeElement(doc, typeId, tile);
    else P.remove(doc, typeId, tile, where);
  }

  function setWall(doc, tile, side, on) {
    return doc.league === "line" ? L.setWall(doc, tile, side, on) : P.setWall(doc, tile, side, on);
  }

  // --- the pointer's gestures ---------------------------------------------------------------------

  function attach(ed, view, panel) {
    const svg = view.svg;
    const state = { pan: null, gesture: null, space: false, last: null };
    ed.tools = { attach: null };

    function tileOf(pick) {
      return pick.tile && !pick.hole ? pick.tile : null;
    }

    // What a click would act on right now, for the hover outline.
    function hoverFor(pick) {
      if (!pick) return null;
      const doc = ed.doc;
      switch (ed.tool) {
        case "wall": {
          if (!pick.tile && !pick.edge) return null;
          const e = pick.edge;
          return e && e.dist < 0.5 ? { kind: "edge", x: e.x, y: e.y, side: e.side } : null;
        }
        case "shape":
          if (pick.rim) return { kind: "rim", side: pick.rim };
          return pick.tile ? { kind: "tile", tile: pick.tile } : null;
        case "eraser": {
          if (pick.glyph) return { kind: "element", id: pick.glyph.id };
          const e = pick.edge;
          if (e && e.dist < REACH && P.hasWall(doc, e.x, e.y, ed.floor, e.side) && !D.isBorder(doc, e.x, e.y, ed.floor, e.side)) return { kind: "edge", x: e.x, y: e.y, side: e.side };
          return tileOf(pick) ? { kind: "tile", tile: pick.tile } : null;
        }
        case "element": {
          if (pick.glyph) return { kind: "element", id: pick.glyph.id };
          const t = typeOf(ed, ed.armed);
          if (!tileOf(pick) || !t) return null;
          if (t.placement === "wall") return { kind: "wallspot", tile: pick.tile, side: pick.side };
          if (t.placement === "corner") return { kind: "corner", tile: pick.tile, corner: pick.corner };
          return { kind: "tile", tile: pick.tile };
        }
        case "select": {
          if (pick.glyph) return { kind: "element", id: pick.glyph.id };
          return tileOf(pick) ? { kind: "tile", tile: pick.tile } : null;
        }
        case "fill":
        case "tile":
          return tileOf(pick) ? { kind: "tile", tile: pick.tile } : null;
        default:
          return null;
      }
    }

    function status() {
      const t = TOOLS[ed.tool];
      ed.say(t.hint);
    }

    // --- pan -----------------------------------------------------------------------------------

    function startPan(ev) {
      state.pan = { x: ev.clientX, y: ev.clientY };
      svg.setPointerCapture(ev.pointerId);
      svg.classList.add("is-panning");
    }

    // --- region select -------------------------------------------------------------------------

    function inRegion(pick) {
      const s = ed.selection;
      if (!s || s.kind !== "region" || !pick.tile || s.z !== ed.floor) return false;
      const r = Sel.rectOf(s);
      return Sel.within(r, pick.tile[0], pick.tile[1]);
    }

    function selectDown(pick, ev) {
      if (pick.glyph && !ev.shiftKey) {
        ed.select({ kind: "element", id: pick.glyph.id });
        return { kind: "dial-or-none", pick };
      }
      if (ed.selection && ed.selection.kind === "element") {
        const dial = dialHit(pick);
        if (dial) return { kind: "dial", element: dial.element };
      }
      const tile = tileOf(pick);
      if (!tile) {
        ed.select(null);
        return null;
      }
      if (inRegion(pick) && !ed.locked) {
        return { kind: "move", from: tile, rect: Sel.rectOf(ed.selection), to: tile, moved: false };
      }
      return { kind: "region", from: tile, to: tile };
    }

    // The element whose dial (the ring of notches round its tile) the pointer is on, if it is selected.
    function dialHit(pick) {
      const s = ed.selection;
      if (!s || s.kind !== "element") return null;
      const element = ed.element(s.id);
      const type = element && typeOf(ed, element.type);
      if (!type || !D.whereKey(type) || ed.locked) return null;
      const cx = element.tile[0] + 0.5;
      const cy = element.tile[1] + 0.5;
      const d = Math.hypot(pick.tx - cx, pick.ty - cy);
      return element.tile[2] === ed.floor && d >= 0.3 && d <= 0.62 ? { element } : null;
    }

    function dialAngleTo(element, pick) {
      const type = typeOf(ed, element.type);
      const dx = pick.tx - (element.tile[0] + 0.5);
      const dy = pick.ty - (element.tile[1] + 0.5);
      if (type.placement === "wall") {
        return Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "east" : "west") : dy > 0 ? "south" : "north";
      }
      return (dy < 0 ? "n" : "s") + (dx < 0 ? "w" : "e");
    }

    // --- wall line -----------------------------------------------------------------------------

    function vertexPath(a, b) {
      // The vertices from a to b along the grid: first across, then down.
      const out = [];
      let [x, y] = a;
      while (x !== b[0]) { const nx = x + Math.sign(b[0] - x); out.push([[x, y], [nx, y]]); x = nx; }
      while (y !== b[1]) { const ny = y + Math.sign(b[1] - y); out.push([[x, y], [x, ny]]); y = ny; }
      return out;
    }

    // The tile edge a unit step between two grid vertices lies on: {tile, side}.
    function edgeOfStep([a, b]) {
      const doc = ed.doc;
      const z = ed.floor;
      if (a[1] === b[1]) {
        const x = Math.min(a[0], b[0]);
        const y = a[1];
        return y < doc.size.length ? { tile: [x, y, z], side: "north" } : { tile: [x, y - 1, z], side: "south" };
      }
      const y = Math.min(a[1], b[1]);
      const x = a[0];
      return x < doc.size.width ? { tile: [x, y, z], side: "west" } : { tile: [x - 1, y, z], side: "east" };
    }

    function wallStep(step, on) {
      const { tile, side } = edgeOfStep(step);
      if (tile[0] < 0 || tile[1] < 0 || tile[0] >= ed.doc.size.width || tile[1] >= ed.doc.size.length) return;
      ed.live((doc) => {
        // A step along an edge that touches a hole or the border is the outer wall: skip it quietly.
        if (D.isBorder(doc, tile[0], tile[1], tile[2], side) && doc.league === "maze") return;
        if (D.isHole(doc, tile[0], tile[1])) return;
        setWall(doc, tile, side, on);
      });
    }

    function straightEnd(start, v) {
      const dx = v[0] - start[0];
      const dy = v[1] - start[1];
      return Math.abs(dx) >= Math.abs(dy) ? [v[0], start[1]] : [start[0], v[1]];
    }

    function wallMove(g, pick, ev) {
      const v = [Math.max(0, Math.min(ed.doc.size.width, pick.vertex[0])), Math.max(0, Math.min(ed.doc.size.length, pick.vertex[1]))];
      g.shift = ev.shiftKey;
      if (ev.shiftKey) {
        const end = straightEnd(g.start, v);
        g.end = end;
        view.setHover({ kind: "line", x1: g.start[0], y1: g.start[1], x2: end[0], y2: end[1] });
        if (end[0] !== g.start[0] || end[1] !== g.start[1]) g.dragged = true;
        return;
      }
      if (v[0] === g.at[0] && v[1] === g.at[1]) return;
      g.dragged = true;
      vertexPath(g.at, v).forEach((step) => wallStep(step, true));
      g.at = v;
      view.setHover(null);
    }

    function wallUp(g) {
      if (!g.dragged) {
        const e = g.pick.edge;
        if (!e) return;
        ed.end("wall");
        ed.edit("wall", (doc) => {
          setWall(doc, [e.x, e.y, ed.floor], e.side, !P.hasWall(doc, e.x, e.y, ed.floor, e.side));
        });
        return;
      }
      if (g.shift && g.end) vertexPath(g.start, g.end).forEach((step) => wallStep(step, true));
      ed.end("wall");
    }

    // --- eraser --------------------------------------------------------------------------------

    function eraserKind(pick) {
      const doc = ed.doc;
      if (pick.glyph) return "element";
      const e = pick.edge;
      if (e && e.dist < REACH && P.hasWall(doc, e.x, e.y, ed.floor, e.side) && !D.isBorder(doc, e.x, e.y, ed.floor, e.side)) return "wall";
      const tile = tileOf(pick);
      if (!tile) return null;
      const types = D.typesOf(doc);
      if (D.elementsOn(doc, tile).some((el) => types[el.type].placement === "fill")) return "fill";
      if (doc.league === "line" && L.tileAt(doc, tile)) return "tile";
      return null;
    }

    function eraseAt(kind, pick) {
      const doc = ed.doc;
      if (kind === "element" && pick.glyph) {
        ed.live((d) => {
          const i = d.elements.findIndex((el) => el.id === pick.glyph.id);
          if (i >= 0) d.elements.splice(i, 1);
        });
      } else if (kind === "wall") {
        const e = pick.edge;
        if (e && e.dist < REACH) ed.live((d) => { if (!D.isBorder(d, e.x, e.y, ed.floor, e.side)) setWall(d, [e.x, e.y, ed.floor], e.side, false); });
      } else if (kind === "fill") {
        const tile = tileOf(pick);
        if (!tile) return;
        const types = D.typesOf(doc);
        ed.live((d) => {
          d.elements = d.elements.filter((el) => !(el.tile.join() === tile.join() && types[el.type].placement === "fill"));
        });
      } else if (kind === "tile") {
        const tile = tileOf(pick);
        if (tile && L.tileAt(doc, tile)) ed.live((d) => L.removeTile(d, tile));
      }
    }

    // --- fill ----------------------------------------------------------------------------------

    function fillType() {
      const t = typeOf(ed, ed.armed);
      return t && t.placement === "fill" ? t : null;
    }

    function hasFill(tile, typeId) {
      return ed.doc.elements.some((e) => e.type === typeId && e.tile.join() === tile.join());
    }

    function paint(g, tile) {
      const t = fillType();
      if (!t) return;
      if (t.id === D.START) {
        ed.live((d) => (d.league === "line" ? L.setStart(d, tile) : P.setStart(d, tile)));
        return;
      }
      if (g.erase) {
        if (hasFill(tile, t.id)) ed.live((d) => removeAt(d, t.id, tile, null));
      } else if (!hasFill(tile, t.id)) {
        ed.live((d) => placeAt(ed, d, t.id, tile, null));
      }
    }

    // --- element -------------------------------------------------------------------------------

    function elementDown(pick, ev) {
      const doc = ed.doc;
      if (pick.glyph && !ev.shiftKey) {
        ed.select({ kind: "element", id: pick.glyph.id });
        return { kind: "dial-or-none", pick };
      }
      const t = typeOf(ed, ed.armed);
      const tile = tileOf(pick);
      if (!t || !tile) {
        if (!t) ed.say("Pick a type in the list first.", true);
        return null;
      }
      if (ed.selection && ed.selection.kind === "element") {
        const dial = dialHit(pick);
        if (dial) return { kind: "dial", element: dial.element };
      }
      const where = t.placement === "wall" ? pick.side : t.placement === "corner" ? pick.corner : null;
      if (ev.shiftKey) {
        // Shift takes one off.
        ed.edit("remove " + t.name, (d) => removeAt(d, t.id, tile, where));
        return null;
      }
      let id = null;
      if (ed.edit("place " + t.name, (d) => { id = placeAt(ed, d, t.id, tile, where).id; })) {
        ed.select({ kind: "element", id });
      }
      void doc;
      return null;
    }

    // --- tile (Line) ---------------------------------------------------------------------------

    function tileAction(tile, first) {
      const design = ed.armedDesign;
      if (!design) {
        ed.say("Pick a design in the list first.", true);
        return;
      }
      const palette = ed.env.palette;
      const found = L.tileAt(ed.doc, tile);
      if (found && found.design === design) {
        if (first) ed.live((d) => L.rotateTile(d, tile, 1));
      } else {
        ed.live((d) => L.placeTile(d, palette, design, tile));
      }
    }

    // --- shape ---------------------------------------------------------------------------------

    function shapeDown(pick, ev) {
      if (pick.rim) {
        if (ev.shiftKey) return null;
        ed.edit("add a " + (pick.rim === "north" || pick.rim === "south" ? "row" : "column"), (d) => P.resize(d, pick.rim, 1));
        view.fit();
        return null;
      }
      const tile = tileOf(pick) || (pick.tile && pick.hole ? pick.tile : null);
      if (!tile) return null;
      if (ev.shiftKey) {
        // The row or column of a border tile that the pointer is nearest the border of.
        const d = ed.doc;
        const borders = [];
        if (tile[0] === 0) borders.push(["west", pick.fx]);
        if (tile[0] === d.size.width - 1) borders.push(["east", 1 - pick.fx]);
        if (tile[1] === 0) borders.push(["north", pick.fy]);
        if (tile[1] === d.size.length - 1) borders.push(["south", 1 - pick.fy]);
        if (!borders.length) {
          ed.say("Only a row or column at the border can be taken off: Shift+click a tile on the edge of the map.", true);
          return null;
        }
        const side = borders.sort((a, b) => a[1] - b[1])[0][0];
        ed.edit("remove a " + (side === "north" || side === "south" ? "row" : "column"), (dd) => P.resize(dd, side, -1));
        view.fit();
        return null;
      }
      return { kind: "shape", erase: !D.isHole(ed.doc, tile[0], tile[1]) };
    }

    function shapeAt(g, pick) {
      if (!pick.tile) return;
      ed.live((d) => P.setHole(d, pick.tile[0], pick.tile[1], g.erase));
    }

    // --- the pointer events --------------------------------------------------------------------

    svg.addEventListener("pointerdown", (ev) => {
      if (view.pinching) return;
      svg.focus({ preventScroll: true });
      if (ev.button === 1 || state.space || ed.tool === "hand") {
        if (ev.button === 0 || ev.button === 1) {
          ev.preventDefault();
          startPan(ev);
        }
        return;
      }
      if (ev.button !== 0) return;
      const pick = view.pick(ev);
      state.last = pick;
      svg.setPointerCapture(ev.pointerId);
      const g = { down: { x: ev.clientX, y: ev.clientY }, pick, pointer: ev.pointerId };
      state.gesture = g;
      const locked = ed.locked && ed.tool !== "select";
      if (locked) {
        ed.say(E.LOCKED, true);
        state.gesture = null;
        return;
      }
      switch (ed.tool) {
        case "select": Object.assign(g, selectDown(pick, ev) || { kind: "none" }); break;
        case "wall": {
          if (!ed.begin()) { state.gesture = null; return; }
          const v = [Math.max(0, Math.min(ed.doc.size.width, pick.vertex[0])), Math.max(0, Math.min(ed.doc.size.length, pick.vertex[1]))];
          Object.assign(g, { kind: "wall", start: v, at: v, dragged: false });
          break;
        }
        case "eraser": {
          const kind = eraserKind(pick);
          if (!kind || !ed.begin()) { state.gesture = null; return; }
          Object.assign(g, { kind: "erase", what: kind });
          eraseAt(kind, pick);
          break;
        }
        case "fill": {
          const tile = tileOf(pick);
          const t = fillType();
          if (!t) { ed.say("Pick a tile type in the list first.", true); state.gesture = null; return; }
          if (!tile || !ed.begin()) { state.gesture = null; return; }
          Object.assign(g, { kind: "fill", erase: t.id !== D.START && hasFill(tile, t.id) });
          paint(g, tile);
          break;
        }
        case "element": Object.assign(g, elementDown(pick, ev) || { kind: "none" }); break;
        case "tile": {
          const tile = tileOf(pick);
          if (!tile || !ed.begin()) { state.gesture = null; return; }
          Object.assign(g, { kind: "tile", last: tile.join() });
          tileAction(tile, true);
          break;
        }
        case "shape": {
          const next = shapeDown(pick, ev);
          if (!next) { state.gesture = null; return; }
          if (!ed.begin()) { state.gesture = null; return; }
          Object.assign(g, next);
          shapeAt(g, pick);
          break;
        }
        default: state.gesture = null;
      }
      if (g.kind === "dial" && !ed.begin()) state.gesture = null;
    });

    svg.addEventListener("pointermove", (ev) => {
      if (view.pinching) {
        state.gesture = null;
        return;
      }
      if (state.pan) {
        view.panBy(ev.clientX - state.pan.x, ev.clientY - state.pan.y);
        state.pan = { x: ev.clientX, y: ev.clientY };
        return;
      }
      const pick = view.pick(ev);
      state.last = pick;
      const g = state.gesture;
      if (!g) {
        view.cursor = null;
        view.setHover(hoverFor(pick));
        return;
      }
      const moved = Math.hypot(ev.clientX - g.down.x, ev.clientY - g.down.y) > DRAG_PX;
      switch (g.kind) {
        case "wall": wallMove(g, pick, ev); break;
        case "erase": eraseAt(g.what, pick); break;
        case "fill": { const tile = tileOf(pick); if (tile) paint(g, tile); break; }
        case "shape": shapeAt(g, pick); break;
        case "tile": {
          const tile = tileOf(pick);
          if (tile && tile.join() !== g.last) { g.last = tile.join(); tileAction(tile, false); }
          break;
        }
        case "region":
          if (pick.tile) {
            g.to = [Math.max(0, Math.min(ed.doc.size.width - 1, pick.tile[0])), Math.max(0, Math.min(ed.doc.size.length - 1, pick.tile[1]))];
            if (moved || g.to.join() !== g.from.join()) {
              ed.selection = { kind: "region", z: ed.floor, x0: g.from[0], y0: g.from[1], x1: g.to[0], y1: g.to[1] };
              view.drawInteraction();
            }
          }
          break;
        case "move":
          if (pick.tile) {
            g.to = pick.tile;
            g.moved = moved;
            const dx = g.to[0] - g.from[0];
            const dy = g.to[1] - g.from[1];
            const r = g.rect;
            view.setHover({ kind: "rect", x0: r.x0 + dx, y0: r.y0 + dy, x1: r.x1 + dx, y1: r.y1 + dy });
          }
          break;
        case "dial-or-none":
          if (moved && ed.selection && ed.selection.kind === "element") {
            const element = ed.element(ed.selection.id);
            if (element && dialHit(g.pick) && ed.begin()) {
              g.kind = "dial";
              g.element = element;
            }
          }
          break;
        case "dial": {
          const where = dialAngleTo(g.element, pick);
          ed.live((d) => P.setDirection(d, g.element.id, where));
          g.element = ed.element(g.element.id) || g.element;
          break;
        }
        default:
      }
    });

    function finish(ev) {
      if (view.pinching) {
        state.gesture = null;
        return;
      }
      if (state.pan) {
        state.pan = null;
        svg.classList.remove("is-panning");
        return;
      }
      const g = state.gesture;
      state.gesture = null;
      if (!g) return;
      const pick = ev ? view.pick(ev) : g.pick;
      switch (g.kind) {
        case "wall": wallUp(g); break;
        case "erase": case "fill": case "tile": case "shape": ed.end(g.kind); break;
        case "dial": {
          ed.end("turn");
          break;
        }
        case "region": {
          if (g.to.join() === g.from.join()) ed.select({ kind: "region", z: ed.floor, x0: g.from[0], y0: g.from[1], x1: g.from[0], y1: g.from[1] });
          else ed.select(ed.selection);
          break;
        }
        case "move": {
          const dx = g.to[0] - g.from[0];
          const dy = g.to[1] - g.from[1];
          if (!dx && !dy) {
            ed.select({ kind: "region", z: ed.floor, x0: g.from[0], y0: g.from[1], x1: g.from[0], y1: g.from[1] });
          } else {
            const r = g.rect;
            ed.edit("move", (d) => { ed.selection = Object.assign({ kind: "region" }, Sel.move(d, r, dx, dy)); });
            ed.select(ed.selection);
          }
          view.setHover(null);
          break;
        }
        default:
      }
      void pick;
      if (ed.drag) ed.end("edit");
      view.setHover(hoverFor(state.last));
    }

    svg.addEventListener("pointerup", finish);
    svg.addEventListener("pointercancel", () => { if (state.gesture) ed.cancel(); state.gesture = null; state.pan = null; });
    svg.addEventListener("pointerleave", () => { if (!state.gesture) view.setHover(null); });
    svg.addEventListener("contextmenu", (ev) => ev.preventDefault());

    ed.on("tool", () => { svg.dataset.activeTool = ed.tool; status(); view.setHover(hoverFor(state.last)); });
    svg.dataset.activeTool = ed.tool;

    // Space held: the next drag pans, whatever the tool.
    ed.space = (down) => { state.space = down; svg.classList.toggle("is-hand", down || ed.tool === "hand"); };
    ed.hoverNow = () => state.last;
    ed.gesturing = () => !!state.gesture;
    ed.tools = { placeAt, removeAt, setWall, hoverFor, TOOLS, status };
    status();
  }

  E.tools = { TOOLS, attach, placeAt, removeAt, setWall };
})(this);
