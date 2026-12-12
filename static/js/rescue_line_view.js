/*
 * What the Line builder shows: a placed tile's design drawn on the grid (a picture, or a drawing
 * the library made, turned by the tile's rotation), the start and restart marks, floor changes, the
 * elements on it, the route's numbers with the side each leaves by; the list of the route's
 * passages beside the grid with a sentence for where it ends; and a PNG of the floor on screen.
 * The grid (rescue_map_edges.js) calls `kit.placed / label / fill`; the builder calls
 * `kit.renderRoute(page)`, `kit.png(name)` and the inspector `kit.inspect(...)`.
 *
 * `core`: { state(), showFloor(z), selectTile(tile) }. The state has `doc`, `env` (designs with
 * their svg, tileBase), `types`, `route` (LineRoute.route(doc)); the course check page passes a
 * state with no route and only a `state`.
 *
 * Browser: window.RCJLineView.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const L = root.RCJLineModel;
  const Marks = root.RCJMapMarks;
  const Rings = root.RCJRings;
  const ARROW = { north: "↑", east: "→", south: "↓", west: "←" };
  const LEVEL = { up: "▲", down: "▼" };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // The picture of a design: its image, or the drawing's svg (made by the server from numbers it
  // checked, parsed here, never built from text), turned `rotation` degrees.
  function picture(design, tileBase, rotation) {
    let node;
    if (design && design.svg) {
      node = document.importNode(new DOMParser().parseFromString(design.svg, "image/svg+xml").documentElement, true);
    } else if (design && design.image) {
      node = el("img");
      node.src = tileBase + design.image;
      node.alt = "";
      node.draggable = false;
    } else {
      node = el("span", "", "?");
    }
    node.classList.add("line-design");
    if (rotation) node.style.transform = "rotate(" + rotation + "deg)";
    return node;
  }

  function countOf(element) {
    const n = (element.attrs || {}).count;
    return Number.isInteger(n) && n > 0 ? n : 1;
  }

  function withCount(name, n) {
    return n > 1 ? name + " ×" + n : name;
  }

  function create(core) {
    const S = core.state;
    const palette = {};
    ((S().env && S().env.designs) || []).forEach((d) => { palette[d.id] = d; });

    // The page's design first (it has the svg), then the one the map's file carries.
    function designFor(s, key) {
      return palette[key] || Object.assign({ id: key }, s.doc.tile_set.designs[key]);
    }

    function stepsAt(s, tile) {
      if (!s.route) return [];
      if (!s.route.byTile) {
        s.route.byTile = {};
        s.route.passages.forEach((p) => { (s.route.byTile[p.tile.join(",")] = s.route.byTile[p.tile.join(",")] || []).push(p); });
      }
      return s.route.byTile[tile.join(",")] || [];
    }

    function typeName(s, id) {
      return (s.types[id] || { name: id }).name;
    }

    function stepTitle(p) {
      if (p.exit === null) return "Step " + (p.n + 1) + ": in from the " + p.enter + ", the line stops";
      if (p.exit === p.enter) return "Step " + (p.n + 1) + ": a dead end, the robot turns round";
      return "Step " + (p.n + 1) + ": in from the " + p.enter + ", out through the " + p.exit;
    }

    function stepMark(p) {
      const badge = el("span", "line-step", String(p.n + 1) + (p.exit === null ? "✕" : p.exit === p.enter ? "↩" : ARROW[p.exit]));
      badge.dataset.step = String(p.n + 1);
      badge.title = stepTitle(p);
      return badge;
    }

    function placed(doc, tile) {
      return !!L.tileAt(doc, tile);
    }

    function label(s, tile) {
      const doc = s.doc;
      const found = L.tileAt(doc, tile);
      const parts = [];
      if (!found) {
        parts.push("No tile");
      } else {
        const design = designFor(s, found.design);
        parts.push((design.name || found.design) + (found.rotation ? ", turned " + found.rotation + "°" : ""));
      }
      if (M.isStart(doc, tile)) parts.push("Start tile");
      if (doc.start2 && doc.start2.x === tile[0] && doc.start2.y === tile[1] && doc.start2.z === tile[2]) parts.push("Restart tile");
      if (found && found.level_up) parts.push("Leads up through the " + found.level_up + " side");
      if (found && found.level_down) parts.push("Leads down through the " + found.level_down + " side");
      M.elementsOn(doc, tile).forEach((e) => {
        parts.push(withCount(Marks.describe(s.types[e.type], e, Rings), countOf(e)));
      });
      const walls = M.SIDES.filter((side) => L.hasWall(doc, tile[0], tile[1], tile[2], side));
      if (walls.length) parts.push("Walls: " + walls.join(", "));
      stepsAt(s, tile).forEach((p) => parts.push(stepTitle(p)));
      return "Tile " + M.tileName(tile) + ": " + parts.join("; ");
    }

    function badge(text, className, title) {
      const node = el("span", "maze-badge " + className, text);
      node.title = title;
      return node;
    }

    // What is on a tile, inside its grid cell.
    function fill(node, s, tile) {
      const doc = s.doc;
      const found = L.tileAt(doc, tile);
      node.classList.toggle("has-design", !!found);
      if (!found) return;
      const design = designFor(s, found.design);
      node.classList.toggle("is-zone", !!design.zone);
      node.append(picture(design, s.env.tileBase, found.rotation));
      if (M.isStart(doc, tile)) node.append(badge("S", "start", "Start tile"));
      if (doc.start2 && doc.start2.x === tile[0] && doc.start2.y === tile[1] && doc.start2.z === tile[2]) node.append(badge("R", "restart", "Restart tile"));
      ["up", "down"].forEach((which) => {
        const side = found["level_" + which];
        if (side) node.append(badge(LEVEL[which] + side.charAt(0).toUpperCase(), "level level-" + which, "Leads " + which + " a floor through the " + side + " side"));
      });
      const marks = el("span", "maze-badges");
      M.elementsOn(doc, tile).forEach((e) => {
        const mark = Marks.node(s.types[e.type], e, Rings);
        const n = countOf(e);
        if (n > 1) {
          mark.textContent += "×" + n;
          mark.title += ", " + n + " times";
        }
        if (e.id === s.selectedElement) mark.classList.add("is-selected");
        marks.append(mark);
      });
      if (marks.children.length) node.append(marks);
      const steps = stepsAt(s, tile);
      if (steps.length) {
        const box = el("span", "line-steps");
        steps.forEach((p) => box.append(stepMark(p)));
        node.append(box);
      }
    }

    // --- the route beside the grid ------------------------------------------------------------

    function endText(s) {
      const route = s.route;
      if (!s.doc.start) return "No start tile.";
      if (!route.passages.length) return "The start tile has no line.";
      const last = route.passages[route.passages.length - 1];
      return {
        goal: "Reaches the exit.",
        zone: "Ends at the evacuation zone.",
        left: "Leaves the line at " + M.tileName(last.tile) + ".",
        loop: "Loops.",
      }[route.end] || "";
    }

    // "again": the robot is on a tile it has been on; "back": it goes the way it came out of it.
    function repeatOf(passages, i) {
      const p = passages[i];
      const before = passages.slice(0, i).filter((q) => q.tile.join(",") === p.tile.join(","));
      if (!before.length) return "";
      return before.some((q) => q.exit === p.enter && q.enter === p.exit && p.enter !== p.exit) ? "back" : "again";
    }

    function passageNode(s, p, i) {
      const row = el("li");
      const open = el("button", "line-passage");
      open.type = "button";
      open.dataset.passage = String(p.n + 1);
      open.append(el("span", "line-passage-n", String(p.n + 1)), el("span", "line-passage-at", M.tileName(p.tile)));
      open.append(el("span", "line-passage-way", p.exit === null ? p.enter + " → no line" : p.exit === p.enter ? p.enter + " (turns round)" : p.enter + " → " + p.exit));
      const notes = [];
      const repeat = repeatOf(s.route.passages, i);
      if (repeat) notes.push(repeat);
      p.elements.forEach((e) => notes.push(withCount(typeName(s, e.type), e.count)));
      if (p.checkpoint) notes.push("Checkpoint");
      if (p.zone) notes.push("Enters the evacuation zone");
      if (notes.length) open.append(el("span", "line-passage-notes muted", "· " + notes.join(" · ")));
      open.addEventListener("click", () => {
        if (p.tile[2] !== S().floor) core.showFloor(p.tile[2]);
        core.selectTile(p.tile);
      });
      row.append(open);
      return row;
    }

    function renderRoute(page) {
      const s = S();
      const list = page.querySelector("[data-line-route]");
      page.querySelector("[data-line-end]").textContent = endText(s);
      list.replaceChildren();
      s.route.passages.forEach((p, i) => list.append(passageNode(s, p, i)));
    }

    // --- a picture of the floor on screen -----------------------------------------------------

    function load(src) {
      return new Promise((resolve) => {
        const image = new Image();
        image.onload = () => resolve(image);
        image.onerror = () => resolve(null);
        image.src = src;
      });
    }

    async function png(name) {
      const s = S();
      const { width, length } = s.doc.size;
      const side = 60;
      const canvas = document.createElement("canvas");
      canvas.width = width * side;
      canvas.height = length * side;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      const tiles = s.doc.tiles.filter((t) => t.z === s.floor);
      const images = await Promise.all(tiles.map((t) => {
        const design = designFor(s, t.design);
        if (design.svg) return load("data:image/svg+xml;charset=utf-8," + encodeURIComponent(design.svg));
        return design.image ? load(s.env.tileBase + design.image) : Promise.resolve(null);
      }));
      ctx.font = "bold 12px sans-serif";
      ctx.textBaseline = "top";
      tiles.forEach((t, i) => {
        const px = t.x * side;
        const py = t.y * side;
        ctx.strokeStyle = "#94a3b8";
        ctx.strokeRect(px + 0.5, py + 0.5, side - 1, side - 1);
        if (images[i]) {
          ctx.save();
          ctx.translate(px + side / 2, py + side / 2);
          ctx.rotate((t.rotation * Math.PI) / 180);
          ctx.drawImage(images[i], -side / 2, -side / 2, side, side);
          ctx.restore();
        }
        const labels = [];
        if (M.isStart(s.doc, [t.x, t.y, t.z])) labels.push("S");
        if (s.doc.start2 && s.doc.start2.x === t.x && s.doc.start2.y === t.y && s.doc.start2.z === t.z) labels.push("R");
        M.elementsOn(s.doc, [t.x, t.y, t.z]).forEach((e) => {
          const type = s.types[e.type];
          labels.push(e.type === "checkpoint" ? "CP" : withCount((type && (type.glyph || type.symbol)) || "?", countOf(e)));
        });
        labels.forEach((text, n) => {
          const w = ctx.measureText(text).width + 6;
          ctx.fillStyle = "rgba(17, 24, 39, .85)";
          ctx.fillRect(px + 2, py + 2 + n * 15, w, 14);
          ctx.fillStyle = "#ffffff";
          ctx.fillText(text, px + 5, py + 3 + n * 15);
        });
      });
      ctx.strokeStyle = "#0f172a";
      ctx.lineWidth = 6;
      ctx.lineCap = "square";
      s.doc.walls.filter((w) => w.z === s.floor).forEach((w) => {
        ctx.beginPath();
        ctx.moveTo(w.x * side, w.y * side);
        ctx.lineTo((w.x + (w.side === "north" ? 1 : 0)) * side, (w.y + (w.side === "north" ? 0 : 1)) * side);
        ctx.stroke();
      });
      const link = document.createElement("a");
      link.download = name + "-F" + s.floor + ".png";
      link.href = canvas.toDataURL("image/png");
      link.click();
    }

    return {
      placed, label, fill, renderRoute, png, designFor,
      inspect: (host, s, tile, helpers) => root.RCJLineInspector.tilePanel(core, host, s, tile, helpers),
    };
  }

  root.RCJLineView = { create, picture, countOf, withCount };
})(this);
