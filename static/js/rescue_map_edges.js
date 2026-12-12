/*
 * The Maze builder's grid: tiles are cells, walls are the edges between them (and the outer wall
 * all round, drawn from the size, never editable). One floor at a time. This module draws and turns
 * pointer and key input into calls on `view.on`; it changes no document itself.
 *
 *  - Wall tool: press on an edge and drag along edges to draw walls (Shift erases); a plain click on
 *    a wall takes it away; a press inside a tile uses the tile's nearest edge. Shift+Arrow on the
 *    focused tile does the same for its edge in that direction.
 *  - Select tool: drag over tiles for a block (the Line builder: a click selects the one tile).
 *  - Other tools: a click reaches `view.on.tile` / `view.on.edge` / `view.on.mark`.
 *  - One tile is the grid's tab stop (roving tabindex); the arrow keys move over the tiles.
 *
 * `view.state()` returns what to draw: { doc, types, model (the document's rules: rescue_map_model.js
 * or rescue_line_model.js; hasWall and the outer-edge sentence differ), floor, tool, locked,
 * analysis, selection, selectedElement, highlight (Set of "x,y,z"), readonly, focus, kit }. `kit`
 * (the Line builder's rescue_line_view.js, none for Maze) draws what is on a tile: kit.placed(doc,
 * tile), kit.label(S, tile), kit.fill(node, S, tile).
 *
 * Browser: window.RCJMapGrid.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const Marks = root.RCJMapMarks;
  const Rings = root.RCJRings;
  const SIDE_LABEL = { north: "north", east: "east", south: "south", west: "west" };

  function el(tag, className) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  // The label of a tile for assistive technology: what is on it and around it.
  function labelOf(S, tile, floating, lost) {
    const doc = S.doc;
    const parts = [];
    if (M.isStart(doc, tile)) parts.push("Start tile");
    M.elementsOn(doc, tile).forEach((e) => {
      const type = S.types[e.type];
      parts.push(Marks.describe(type, e, Rings) + (e.edge ? " on the " + e.edge + " edge" : ""));
    });
    const to = M.stairsOf(doc, tile);
    if (to !== null) parts.push("Floor change to floor " + to);
    const walls = M.SIDES.filter((side) => M.hasWall(doc, tile[0], tile[1], tile[2], side));
    parts.push(walls.length ? "Walls: " + walls.map((s) => SIDE_LABEL[s]).join(", ") : "No walls");
    if (lost) parts.push("Not reachable from the start");
    else if (floating) parts.push("Floating");
    return "Tile " + M.tileName(tile) + ": " + parts.join("; ");
  }

  // Which side of a tile a point in it is closest to.
  function nearestSide(rect, clientX, clientY) {
    const d = {
      north: clientY - rect.top,
      south: rect.bottom - clientY,
      west: clientX - rect.left,
      east: rect.right - clientX,
    };
    return M.SIDES.reduce((best, side) => (d[side] < d[best] ? side : best), "north");
  }

  function create(host, view) {
    let focus = null;
    let stroke = null;
    let drag = null;
    const on = view.on;

    function tileOf(node) {
      const t = node && node.closest && node.closest(".maze-tile");
      return t ? [Number(t.dataset.x), Number(t.dataset.y), Number(t.dataset.z)] : null;
    }

    function edgeOf(node) {
      const e = node && node.closest && node.closest(".maze-edge");
      return e ? { tile: [Number(e.dataset.x), Number(e.dataset.y), Number(e.dataset.z)], side: e.dataset.side, node: e } : null;
    }

    function render() {
      const S = view.state();
      const { doc, types } = S;
      const { width, length } = doc.size;
      const z = S.floor;
      const hadFocus = host.contains(document.activeElement);
      if (!focus || focus[2] !== z || focus[0] >= width || focus[1] >= length) focus = [0, 0, z];
      host.replaceChildren();
      host.classList.toggle("is-readonly", !!S.readonly);
      host.classList.toggle("tool-wall", S.tool === "wall");
      host.classList.toggle("line-grid", !!S.kit);
      host.style.gridTemplateColumns = "var(--edge) repeat(" + width + ", var(--tile) var(--edge))";
      host.style.gridTemplateRows = "var(--edge) repeat(" + length + ", var(--tile) var(--edge))";
      const analysis = S.analysis && S.analysis.enabled ? S.analysis : null;
      for (let gy = 0; gy <= 2 * length; gy += 1) {
        for (let gx = 0; gx <= 2 * width; gx += 1) {
          const tx = gx % 2 === 1;
          const ty = gy % 2 === 1;
          if (!tx && !ty) host.appendChild(postNode(S, gx / 2, gy / 2, z));
          else if (tx && ty) host.appendChild(tileNode(S, analysis, (gx - 1) / 2, (gy - 1) / 2, z));
          else host.appendChild(edgeNode(S, gx, gy, z, tx));
        }
      }
      if (hadFocus) tileButton(focus).focus();
    }

    function tileButton(tile) {
      return host.querySelector('.maze-tile[data-x="' + tile[0] + '"][data-y="' + tile[1] + '"]');
    }

    function tileNode(S, analysis, x, y, z) {
      const tile = [x, y, z];
      const doc = S.doc;
      const at = M.key(x, y, z);
      const node = el("button", "maze-tile");
      node.type = "button";
      node.dataset.x = x;
      node.dataset.y = y;
      node.dataset.z = z;
      node.tabIndex = focus[0] === x && focus[1] === y ? 0 : -1;
      if (S.readonly && (!S.kit || S.kit.placed(doc, tile))) node.dataset.checkTile = at;
      node.classList.toggle("is-selected", !!S.selection && root.RCJMapSelection.contains(S.selection, tile));
      node.classList.toggle("is-flagged", !!S.highlight && S.highlight.has(at));
      node.classList.toggle("is-start", M.isStart(doc, tile));
      node.title = "Tile " + M.tileName(tile);
      if (S.selectedElement || S.selection) node.setAttribute("aria-pressed", String(!!S.selection && root.RCJMapSelection.contains(S.selection, tile)));
      if (S.kit) {
        node.setAttribute("aria-label", S.kit.label(S, tile));
        S.kit.fill(node, S, tile);
        return node;
      }
      const blocking = M.elementsOn(doc, tile).map((e) => S.types[e.type]).find((t) => t && !M.onEdge(t) && M.flag(t, "no_entry"));
      if (blocking) {
        node.classList.add("is-blocked");
        node.style.setProperty("--swatch", blocking.colour || "#111827");
      }
      const lost = !!analysis && analysis.hasStart && !analysis.reachable.has(at);
      const floating = !!analysis && analysis.hasStart && !lost && !analysis.linear.has(at) && !blocking;
      node.classList.toggle("is-unreachable", lost);
      node.classList.toggle("is-floating", floating);
      node.setAttribute("aria-label", labelOf(S, tile, floating, lost));
      if (floating) {
        const label = el("span", "maze-floating-label");
        label.textContent = "Floating";
        node.appendChild(label);
      }
      if (M.isStart(doc, tile)) {
        const badge = el("span", "maze-badge start");
        badge.textContent = "S";
        node.appendChild(badge);
      }
      const to = M.stairsOf(doc, tile);
      if (to !== null) {
        const badge = el("span", "maze-badge elevator");
        badge.textContent = "F" + to;
        badge.title = "Floor change to floor " + to;
        node.appendChild(badge);
      }
      const badges = el("span", "maze-badges");
      M.elementsOn(doc, tile).forEach((e) => {
        const mark = Marks.node(S.types[e.type], e, Rings);
        if (e.id === S.selectedElement) mark.classList.add("is-selected");
        (e.edge ? node : badges).appendChild(mark);
      });
      if (badges.children.length) node.appendChild(badges);
      return node;
    }

    // The corner where edges meet at line (x, y): dark when any of the four edges around it is a wall.
    function postNode(S, x, y, z) {
      const { width, length } = S.doc.size;
      const has = S.model.hasWall;
      const across = (c) => c >= 0 && c < width && (y < length ? has(S.doc, c, y, z, "north") : has(S.doc, c, length - 1, z, "south"));
      const down = (r) => r >= 0 && r < length && (x < width ? has(S.doc, x, r, z, "west") : has(S.doc, width - 1, r, z, "east"));
      const post = el("div", "maze-post");
      post.dataset.x = x;
      post.dataset.y = y;
      post.classList.toggle("is-wall", across(x - 1) || across(x) || down(y - 1) || down(y));
      return post;
    }

    // gx, gy: lattice place; horizontal edges sit at odd gx, vertical ones at odd gy.
    function edgeNode(S, gx, gy, z, horizontal) {
      const { width, length } = S.doc.size;
      let x, y, side;
      if (horizontal) {
        x = (gx - 1) / 2;
        y = gy / 2;
        side = y === length ? "south" : "north";
        if (y === length) y -= 1;
      } else {
        x = gx / 2;
        y = (gy - 1) / 2;
        side = x === width ? "east" : "west";
        if (x === width) x -= 1;
      }
      const node = el("div", "maze-edge " + (horizontal ? "is-horizontal" : "is-vertical"));
      node.dataset.x = x;
      node.dataset.y = y;
      node.dataset.z = z;
      node.dataset.side = side;
      const border = M.isBorder(S.doc, x, y, z, side);
      node.classList.toggle("is-border", border);
      node.classList.toggle("is-wall", S.model.hasWall(S.doc, x, y, z, side));
      node.setAttribute("aria-hidden", "true");
      return node;
    }

    function paintEdge(info, on_) {
      info.node.classList.toggle("is-wall", on_);
    }

    // The wall edge under a pointer (a drag crosses edges, not tiles), null for none or the outer wall.
    function edgeAtPoint(x, y) {
      const info = edgeOf(document.elementFromPoint(x, y));
      return info && !info.node.classList.contains("is-border") ? info : null;
    }

    function touch(info) {
      const [wx, wy, wz, ws] = M.canonicalEdge(info.tile[0], info.tile[1], info.tile[2], info.side);
      const own = wx + "," + wy + "," + wz + "," + ws;
      if (stroke.edges.has(own)) return;
      stroke.edges.add(own);
      stroke.last = info;
      const changed = on.wall(info.tile, info.side, !stroke.erase);
      if (changed) paintEdge(info, !stroke.erase);
    }

    host.addEventListener("pointerdown", (ev) => {
      const S = view.state();
      if (ev.button !== 0 || S.locked || S.readonly) return;
      if (S.tool === "wall") {
        let info = edgeOf(ev.target);
        const tile = tileOf(ev.target);
        if (!info && tile) {
          const side = nearestSide(ev.target.closest(".maze-tile").getBoundingClientRect(), ev.clientX, ev.clientY);
          info = { tile, side, node: host.querySelector(edgeSelector(S, tile, side)) };
        }
        if (!info) return;
        ev.preventDefault();
        if (M.isBorder(S.doc, info.tile[0], info.tile[1], info.tile[2], info.side)) {
          on.say(S.model.BORDER_MESSAGE || "The outer wall can't be changed.", true);
          return;
        }
        const had = S.model.hasWall(S.doc, info.tile[0], info.tile[1], info.tile[2], info.side);
        stroke = { erase: ev.shiftKey, edges: new Set(), had, point: [ev.clientX, ev.clientY], first: info, last: info };
        on.strokeStart();
        touch(info);
        host.setPointerCapture(ev.pointerId);
      } else if (S.tool === "select") {
        const tile = tileOf(ev.target);
        if (!tile) return;
        ev.preventDefault();
        if (S.kit) return on.select(tile, tile);
        drag = { from: tile };
        on.select(tile, tile);
        host.setPointerCapture(ev.pointerId);
      }
    });

    function edgeSelector(S, tile, side) {
      const [x, y, z, s] = M.canonicalEdge(tile[0], tile[1], tile[2], side);
      const border = M.isBorder(S.doc, tile[0], tile[1], tile[2], side);
      const own = border ? [tile[0], tile[1], side] : [x, y, s];
      return '.maze-edge[data-x="' + own[0] + '"][data-y="' + own[1] + '"][data-side="' + own[2] + '"]';
    }

    host.addEventListener("pointermove", (ev) => {
      if (stroke) {
        // Sample the path between two events, so a fast drag does not skip an edge.
        const [px, py] = stroke.point;
        const steps = Math.max(1, Math.ceil(Math.hypot(ev.clientX - px, ev.clientY - py) / 5));
        for (let i = 1; i <= steps; i += 1) {
          const info = edgeAtPoint(px + ((ev.clientX - px) * i) / steps, py + ((ev.clientY - py) * i) / steps);
          if (info) touch(info);
        }
        stroke.point = [ev.clientX, ev.clientY];
      } else if (drag) {
        const tile = tileOf(document.elementFromPoint(ev.clientX, ev.clientY));
        if (tile && tile[2] === drag.from[2]) on.select(drag.from, tile);
      }
    });

    function finish() {
      if (stroke) {
        // A click on one wall that was there takes it away (the stroke only drew where it was).
        if (stroke.edges.size === 1 && stroke.had && !stroke.erase) {
          const info = stroke.first;
          if (on.wall(info.tile, info.side, false)) paintEdge(info, false);
        }
        stroke = null;
        on.strokeEnd();
      }
      drag = null;
    }
    host.addEventListener("pointerup", finish);
    host.addEventListener("pointercancel", finish);

    host.addEventListener("click", (ev) => {
      const S = view.state();
      if (S.locked || S.readonly) return;
      const keyboard = ev.detail === 0;
      const tile = tileOf(ev.target);
      if (tile) {
        focus = tile;
        const mark = ev.target.closest(".maze-mark");
        if (mark && on.mark(mark.dataset.element, ev)) return;
        if (S.tool === "wall" || (S.tool === "select" && !keyboard)) return;
        const rect = ev.target.closest(".maze-tile").getBoundingClientRect();
        on.tile(tile, { keyboard, shift: ev.shiftKey, side: keyboard ? null : nearestSide(rect, ev.clientX, ev.clientY) });
        return;
      }
      const edge = edgeOf(ev.target);
      if (edge && S.tool === "element") {
        const rect = edge.node.getBoundingClientRect();
        const horizontal = edge.node.classList.contains("is-horizontal");
        const first = horizontal ? ev.clientY < rect.top + rect.height / 2 : ev.clientX < rect.left + rect.width / 2;
        let at = edge.tile;
        let side = edge.side;
        if (first && !edge.node.classList.contains("is-border")) {
          // the tile before the edge (above it, or to its left) owns the other side
          at = horizontal ? [edge.tile[0], edge.tile[1] - 1, edge.tile[2]] : [edge.tile[0] - 1, edge.tile[1], edge.tile[2]];
          side = horizontal ? "south" : "east";
        }
        on.tile(at, { keyboard: false, shift: ev.shiftKey, side });
      }
    });

    host.addEventListener("keydown", (ev) => {
      const S = view.state();
      const tile = tileOf(ev.target);
      const arrow = { ArrowUp: "north", ArrowRight: "east", ArrowDown: "south", ArrowLeft: "west" }[ev.key];
      if (!tile || !arrow || ev.ctrlKey || ev.metaKey) return;
      ev.preventDefault();
      if (ev.altKey) {
        if (!S.locked) on.moveKey(arrow);
      } else if (ev.shiftKey) {
        if (!S.locked) on.edgeKey(tile, arrow);
      } else {
        const [dx, dy] = M.DELTA[arrow];
        const next = [tile[0] + dx, tile[1] + dy, tile[2]];
        if (M.inside(S.doc, next[0], next[1], next[2])) focusTile(next);
      }
    });

    function focusTile(tile) {
      const old = tileButton(focus || tile);
      if (old) old.tabIndex = -1;
      focus = tile;
      const button = tileButton(tile);
      if (button) {
        button.tabIndex = 0;
        button.focus();
      }
    }

    return {
      render,
      focusTile,
      focused: () => focus,
      tileButton,
    };
  }

  root.RCJMapGrid = { create, nearestSide };
})(this);
