/**
 * The checklist of one saved course. The server keeps the ticks (who, when) for everyone checking
 * the map; this draws them over the editor's read-only grid, one floor at a time, ticks a tile
 * at once and saves it, and asks the server again when the window gets focus back.
 */
window.rcjCourseCheck = function (root, state, renderFloor) {
  "use strict";

  const count = root.querySelector("[data-check-count]");
  const progress = root.querySelector("progress");
  const reset = root.querySelector("[data-check-reset]");
  const floors = root.querySelector("[data-check-floors]");
  const info = root.querySelector("[data-tick-info]");
  const markReady = root.querySelector("[data-mark-ready]");
  const total = state.tiles.length;
  if (!total) {
    count.textContent = gettext("This map has no tiles to check.");
    return;
  }
  root.querySelector("[data-check-controls]").hidden = false;
  progress.max = total;

  let ticks = { ...state.ticks };
  let pending = 0; // saves not answered yet: their answers are not drawn over a newer tap

  function tileLabel(key) {
    const [x, y, z] = key.split(",").map(Number);
    return interpolate(gettext("F%(floor)s · Row %(row)s, column %(column)s"), { floor: z, row: y + 1, column: x + 1 }, true);
  }

  function tickText(key) {
    const tick = ticks[key];
    return tick
      ? interpolate(gettext("%(tile)s, ticked by %(name)s, %(when)s"),
        { tile: tileLabel(key), name: tick.by.name, when: window.RCJLocalTime.whenText(tick.at) }, true)
      : interpolate(gettext("%(tile)s, not ticked"), { tile: tileLabel(key) }, true);
  }

  function paint(tile) {
    const key = tile.dataset.checkTile;
    tile.dataset.mark = ticks[key] ? "ticked" : "unchecked";
    tile.title = tickText(key);
    tile.setAttribute("aria-label", tile.title);
  }

  function showFloor(z) {
    renderFloor(z);
    root.querySelectorAll("[data-check-tile]").forEach(paint);
    Array.from(floors.children).forEach((button, index) => {
      button.setAttribute("aria-pressed", index === z);
    });
  }

  function summarize() {
    const done = Object.keys(ticks).length;
    progress.value = done;
    count.textContent = interpolate(
      done === total ? gettext("All %(total)s tiles ticked") : gettext("%(done)s of %(total)s ticked"),
      { done, total }, true);
    reset.disabled = !done;
    if (markReady) markReady.hidden = done !== total || state.mustFix > 0;
  }

  function show() {
    root.querySelectorAll("[data-check-tile]").forEach(paint);
    summarize();
  }

  async function ask(method, body) {
    const csrf = root.querySelector("[name=csrfmiddlewaretoken]").value;
    const response = await fetch(root.dataset.tickUrl, {
      method,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf },
      body: body && JSON.stringify(body),
    });
    if (!response.ok) throw new Error(response.status);
    return response.json();
  }

  function take(answer) {
    if (String(answer.ready ? 1 : 0) !== root.dataset.ready) {
      window.location.reload(); // someone marked the map ready, or back to draft
      return;
    }
    ticks = answer.ticks;
    show();
  }

  let queue = Promise.resolve(); // one save at a time, so the server sees the taps in order
  function save(tiles, ticked) {
    tiles.forEach(key => { if (ticked) ticks[key] = ticks[key] || { by: { name: pgettext("ticked by", "you") }, at: new Date().toISOString() }; else delete ticks[key]; });
    show();
    pending += 1;
    queue = queue.then(() => ask("POST", { tiles, ticked })).then(answer => {
      pending -= 1;
      if (!pending) take(answer);
    }, () => {
      pending -= 1;
      info.textContent = gettext("Could not save the tick. Showing what is saved.");
      refresh();
    });
  }

  async function refresh() {
    if (pending) return;
    try {
      const answer = await ask("GET");
      if (!pending) take(answer);
    } catch {
      // Offline for a moment: the ticks on screen stay until the next focus.
    }
  }

  if (state.floors > 1) {
    for (let z = 0; z < state.floors; z++) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm";
      button.textContent = interpolate(gettext("Floor %(floor)s"), { floor: z }, true);
      button.addEventListener("click", () => showFloor(z));
      floors.append(button);
    }
  }
  root.addEventListener("click", event => {
    const tile = event.target.closest("[data-check-tile]");
    if (!tile) return;
    const key = tile.dataset.checkTile;
    save([key], !ticks[key]);
    info.textContent = tickText(key);
  });
  root.addEventListener("focusin", event => {
    const tile = event.target.closest("[data-check-tile]");
    if (tile) info.textContent = tickText(tile.dataset.checkTile);
  });
  reset.addEventListener("click", () => {
    window.rcjConfirm(gettext("Remove every tick on every floor of this course?"), () => save(Object.keys(ticks), false),
      pgettext("button", "Reset"), { danger: true, anchor: reset });
  });
  window.addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  showFloor(0);
  summarize();
};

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

  const el = window.rcj.el;

  // A design as an <img> that fills its tile: its shapes drawn as an SVG image.
  function designImage(design, tile) {
    const img = el("img", "line-design");
    img.alt = "";
    const svg = E.draw.svg("svg", { xmlns: "http://www.w3.org/2000/svg", viewBox: "0 0 300 300", width: 300, height: 300 });
    svg.appendChild(E.draw.design(design));
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(new XMLSerializer().serializeToString(svg));
    const turns = [];
    if (tile.rotation) turns.push("rotate(" + tile.rotation + "deg)");
    if (tile.mirror) turns.push("scaleX(-1)");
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
      node.title = interpolate(gettext("Tile %(x)s, %(y)s"), { x: x + 1, y: y + 1 }, true);
      if (line) {
        const tile = placed.get(key);
        if (!tile) return node;
        node.dataset.checkTile = key;
        node.appendChild(designImage(doc.tile_set.designs[tile.design], tile));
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
            const other = tx
              ? (side === "south" ? null : y > 0 ? x + "," + (y - 1) : null)
              : (side === "east" ? null : x > 0 ? (x - 1) + "," + y : null);
            const hasTile = !holes.has(x + "," + y) || (other !== null && !holes.has(other));
            const border = D.isBorder(doc, x, y, z, side) || (holes.has(x + "," + y) && other !== null && !holes.has(other));
            const wall = hasTile && (border ? !line : E.place.hasWall(doc, x, y, z, side));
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
    const state = JSON.parse(document.getElementById("check-state").textContent);
    root.rcjCourseCheck(page, { ...state, floors: doc.size.floors }, (floor) => grid.render(floor));
  });
})(this);
