/*
 * The read-only grid of the course check page: a saved map document drawn as tiles (buttons the
 * checklist marks), walls and, for a Line map, the design on each placed tile. One floor at a time.
 * It reads the same document as the editor (rescue_editor_doc.js) and draws designs with
 * rescue_editor_draw.js; it never changes a document.
 *
 * Browser: window.RCJCourseGrid.
 */
(function (root) {
  "use strict";

  const E = root.RCJEditor;
  const D = E.doc;

  function el(tag, className) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  // A design as an <img> that fills its tile: a picture, or its shapes drawn as an SVG image.
  function designImage(design, tile, base) {
    const img = el("img", "line-design");
    img.alt = "";
    if (design.kind === "picture" || !(design.shapes || []).length) {
      img.src = base + design.image;
    } else {
      const svg = E.draw.svg("svg", { xmlns: "http://www.w3.org/2000/svg", viewBox: "0 0 300 300", width: 300, height: 300 });
      svg.appendChild(E.draw.design(design, base));
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(new XMLSerializer().serializeToString(svg));
    }
    const turns = [];
    if (tile.mirror) turns.push("scaleX(-1)");
    if (tile.rotation) turns.push("rotate(" + tile.rotation + "deg)");
    if (turns.length) img.style.transform = turns.join(" ");
    return img;
  }

  function create(host, doc, env) {
    const line = doc.league === "line";
    const types = D.typesOf(doc);
    const placed = new Map((doc.tiles || []).map((t) => [D.key(t.x, t.y, t.z), t]));

    function tileNode(x, y, z) {
      const key = D.key(x, y, z);
      const node = el("button", "maze-tile");
      node.type = "button";
      node.dataset.x = x;
      node.dataset.y = y;
      node.dataset.z = z;
      node.title = "Tile " + (x + 1) + ", " + (y + 1);
      if (line) {
        const tile = placed.get(key);
        if (!tile) return node;
        node.dataset.checkTile = key;
        node.appendChild(designImage(doc.tile_set.designs[tile.design], tile, env.tileBase || ""));
      } else {
        node.dataset.checkTile = key;
      }
      const here = D.elementsOn(doc, [x, y, z]);
      const covered = here.map((e) => types[e.type]).find((t) => t && D.effect(t, "no_entry"));
      if (covered) {
        node.classList.add("is-blocked");
        node.style.setProperty("--swatch", covered.colour);
      }
      const start = doc.start ? [doc.start.x, doc.start.y, doc.start.z] : null;
      if ((start ? [start] : D.roleTiles(doc, "start")).some((s) => D.key(...s) === key)) {
        const badge = el("span", "maze-badge start");
        badge.textContent = "S";
        node.appendChild(badge);
      }
      const badges = el("span", "maze-badges");
      here.forEach((e) => {
        const t = types[e.type];
        if (!t || D.effect(t, "no_entry")) return;
        const mark = el("span", "maze-mark is-badge");
        mark.style.setProperty("--swatch", t.colour);
        mark.textContent = E.draw.initials(t.name) + (D.whereOf(e) ? " " + D.whereOf(e)[0].toUpperCase() : "");
        mark.title = t.name;
        badges.appendChild(mark);
      });
      if (badges.children.length) node.appendChild(badges);
      return node;
    }

    function render(z) {
      const { width, length } = doc.size;
      const holes = D.holeSet(doc);
      host.replaceChildren();
      host.classList.toggle("line-grid", line);
      host.classList.add("is-readonly");
      host.style.gridTemplateColumns = "var(--edge) repeat(" + width + ", var(--tile) var(--edge))";
      host.style.gridTemplateRows = "var(--edge) repeat(" + length + ", var(--tile) var(--edge))";
      for (let gy = 0; gy <= 2 * length; gy += 1) {
        for (let gx = 0; gx <= 2 * width; gx += 1) {
          const tx = gx % 2 === 1;
          const ty = gy % 2 === 1;
          if (tx && ty) {
            const x = (gx - 1) / 2;
            const y = (gy - 1) / 2;
            host.appendChild(holes.has(x + "," + y) ? el("div") : tileNode(x, y, z));
          } else if (!tx && !ty) {
            const post = el("div", "maze-post");
            host.appendChild(post);
          } else {
            const edge = el("div", "maze-edge " + (tx ? "is-horizontal" : "is-vertical"));
            let x;
            let y;
            let side;
            if (tx) {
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
            const border = D.isBorder(doc, x, y, z, side);
            const wall = !holes.has(x + "," + y) && (border ? !line : E.place.hasWall(doc, x, y, z, side));
            edge.classList.toggle("is-border", border);
            edge.classList.toggle("is-wall", wall);
            edge.setAttribute("aria-hidden", "true");
            host.appendChild(edge);
          }
        }
      }
    }

    return { render };
  }

  root.RCJCourseGrid = { create };

  // The course check page: the check list over this grid.
  document.addEventListener("DOMContentLoaded", () => {
    const page = document.querySelector("[data-map-check]");
    if (!page) return;
    const doc = JSON.parse(document.getElementById("map-document").textContent);
    const env = JSON.parse(document.getElementById("map-environment").textContent);
    const grid = create(page.querySelector("[data-maze-grid]"), doc, env);
    const sized = { width: doc.size.width, length: doc.size.length, height: doc.size.floors };
    root.rcjCourseCheck(page, doc.league === "line" ? { ...sized, tiles: doc.tiles } : sized, (floor) => grid.render(floor));
  });
})(this);
