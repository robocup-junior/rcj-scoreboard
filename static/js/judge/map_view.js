/*
 * The map of the Scoring and Review pages, Line and Maze: the map editor's own picture of the map
 * document (rescue_editor_picture.js: only the tiles that exist, a Line map with no line at the
 * field's end) with one tap target per tile that holds something to score, and over a Line map the
 * frame of the stretch on show.
 *
 * What a tap does (Model.tap, "tile"): a tile with one plain yes/no row is scored by the tap and shows
 * a check mark (tap again takes it back); any other tile (several rows, one element passed in two
 * directions, a row with numbers or fields such as a blue tile's visits or a victim's entry) opens a
 * small list anchored to the tile with one row per element and direction:
 * a check box, and a stepper for each number. The tile shows ticked/total (e.g. "2/3 ✓") and the
 * count entered. Tiles are real buttons: Enter and Space tap, Esc closes the list and gives the tile
 * the focus back (renderer.js). The design preview draws the tiles of its map and no taps. Read only
 * (Review and sign, the captain's step): the same marks, every tile off, no list and no frame.
 *
 * Browser: window.RCJJudge.maps.view(ctx, readOnly).
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.maps = J.maps || {};
  const M = J.Model;

  const pct = (f) => `${(f * 100).toFixed(3)}%`;
  const tileOf = (key) => key.split(",").map(Number);
  const { T, WALL, picture } = root.RCJEditor.picture;
  const PAD = WALL / 2; // the picture's margin, half a wall

  // The picture's shape and where a tile lies in it (fractions 0..1).
  const shape = (map) => ({ w: map.width * T + 2 * PAD, h: map.length * T + 2 * PAD });
  function rect(map, x, y) {
    const { w, h } = shape(map);
    return { l: (PAD + x * T) / w, t: (PAD + y * T) / h, w: T / w, h: T / h };
  }

  // The <svg> of each floor of a map, drawn once per bundle.
  const drawn = new WeakMap();
  function svgOf(map, z) {
    const floors = drawn.get(map.doc) || drawn.set(map.doc, {}).get(map.doc);
    if (!floors[z]) {
      const node = picture(map.doc, z);
      node.setAttribute("class", "rj-img");
      node.setAttribute("role", "img");
      node.setAttribute("aria-label", `The map${(map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}`);
      floors[z] = node.outerHTML;
    }
    return floors[z];
  }

  // The stretch on show (the run's own unless the judge opened another): its tiles tinted, its outer edges 4 px orange.
  function frame(map, cur, z) {
    const tiles = new Set(cur.tiles.filter((t) => t.endsWith(`,${z}`)).map((t) => t.split(",").slice(0, 2).join(",")));
    return [...tiles].map((key) => {
      const [x, y] = key.split(",").map(Number);
      const edges = [[0, -1, "top"], [0, 1, "bottom"], [-1, 0, "left"], [1, 0, "right"]]
        .filter(([dx, dy]) => !tiles.has(`${x + dx},${y + dy}`))
        .map(([, , side]) => `border-${side}-width:4px`)
        .join(";");
      const r = rect(map, x, y);
      return `<div class="rj-frame-tile" aria-hidden="true" style="left:${pct(r.l)};top:${pct(r.t)};width:${pct(r.w)};height:${pct(r.h)};${edges}"></div>`;
    }).join("");
  }

  // The map used when the stage has none yet, so the designer can still show tiles.
  const FAKE = { id: 0, name: "", width: 8, length: 5, floors: 1, rounds: [], rows: [] };
  const ARROWS = ["→", "←", "↑", "↓"];

  // --- what a tile says ---------------------------------------------------------------------------

  // The lines of a tile's badge: ticked/total, and what was counted (a zero count is told only on a tile with no tick).
  function badge(sum) {
    if (sum.lone) return [];
    const parts = [];
    if (sum.ticks) parts.push(`${sum.done}/${sum.ticks} ✓`);
    if (sum.numbers && (sum.count > 0 || !sum.ticks)) parts.push(`×${sum.count}`);
    return parts;
  }

  function tileLabel(ctx, key, sum, readOnly) {
    const [x, y, z] = tileOf(key);
    const names = sum.rows.map((row) => M.rowName(ctx.b, row)).join(", ") || "Tile";
    const where = `column ${x + 1}, row ${y + 1}${(ctx.map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}`;
    const state = sum.lone ? (sum.done ? "scored" : "not scored") : badge(sum).join(", ") || "nothing yet";
    return `${names}, ${where}: ${state}${readOnly ? "" : sum.lone ? ", tap to change" : ", tap to open"}`;
  }

  function tileHtml(ctx, map, key, cur, readOnly) {
    const { b, s } = ctx;
    const [x, y] = tileOf(key);
    const r = rect(map, x, y);
    const sum = M.tileSummary(b, s, key);
    const all = sum.ticks > 0 && sum.done === sum.ticks;
    const other = !!cur && sum.rows.length > 0 && sum.rows.every((row) => row.round && row.round !== cur.id);
    const open = !readOnly && s.selected_row === key;
    const cls = `rj-maptile${all ? " is-on" : ""}${other ? " is-other" : ""}${open ? " is-seltile" : ""}`;
    const pos = `left:${pct(r.l)};top:${pct(r.t)};width:${pct(r.w)};height:${pct(r.h)}`;
    const badges = badge(sum).length || readOnly ? badge(sum) : ["+"];
    const mark = sum.lone ? `<span class="rj-box" aria-hidden="true">${all ? "✓" : ""}</span>` : badges.map((p) => `<span class="rj-badge" aria-hidden="true">${ctx.esc(p)}</span>`).join("");
    const state = sum.lone ? ` aria-pressed="${all}"` : readOnly ? "" : ` aria-haspopup="dialog" aria-expanded="${open}"`;
    return `<button type="button" class="${cls}" style="${pos}" data-a="tile" data-id="${key}" aria-label="${ctx.esc(tileLabel(ctx, key, sum, readOnly))}"${state}${readOnly || ctx.ro || ctx.design ? " disabled" : ""}>${mark}</button>`;
  }

  // --- the list of a tile ---------------------------------------------------------------------------

  // The name of a row with the way the route passes the tile (an arrow) when one element is on it twice.
  function rowTitle(ctx, row, same) {
    const name = ctx.esc(M.rowName(ctx.b, row));
    const dir = /#(\d+)$/.exec(row.id);
    return dir && same > 1 && ctx.b.league === "line" ? `<span class="rj-dir" aria-hidden="true">${ARROWS[Number(dir[1])] || "↔"}</span> ${name}` : name;
  }

  function popup(ctx, sel) {
    const { b, s } = ctx;
    const sum = M.tileSummary(b, s, sel);
    if (!sum.rows.length && !sum.extra) return "";
    const [x, y, z] = tileOf(sel);
    // A number a block shown on this tile fills is entered there, once: the row does not draw its own stepper for it.
    const claimed = J.Flow.tileFields(b, s, sel);
    const items = sum.rows.map((row) => {
      const st = M.rowState(b, s, row);
      const f = { ...M.rowFields(b, row) };
      f.numbers = f.numbers.filter((n) => !claimed.has(`${row.id}.${n.key}`));
      if (f.kind === "list" && !f.tick && !f.numbers.length) return "";
      const same = sum.rows.filter((o) => o.input === row.input && o.type === row.type).length;
      const title = rowTitle(ctx, row, same);
      const toggle = f.kind === "ticks" || f.tick
        ? ctx.btn(ctx, `<span class="rj-box" aria-hidden="true">${st.done ? "✓" : ""}</span> ${title}`, { a: "row", id: row.id }, `rj-toggle ${st.done ? "is-on" : ""}`, { pressed: st.done, aria: `${M.rowName(b, row)}: ${st.done ? "scored" : "not scored"}` })
        : `<div class="rj-label">${title}</div>`;
      const steps = f.numbers.map((n) => {
        const v = st.values[n.key];
        const act = (op) => ({ a: "row-step", id: row.id, key: n.key, d: op === "inc" ? 1 : -1 });
        return `<div class="rj-row rj-between"><span>${ctx.esc(n.label)}</span>${J.util.stepper(ctx, n.label, v, st.bounds[n.key], act, true)}</div>`;
      }).join("");
      return `<div class="rj-tile-row">${toggle}${steps}</div>`;
    }).join("") + J.blocks.tileGroupsHtml(ctx, sel);
    const title = `Column ${x + 1}, row ${y + 1}${(ctx.map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}`;
    return `<section class="rj-tilepop" role="dialog" aria-label="${ctx.esc(title)}" data-tile="${sel}"><div class="rj-row rj-between"><h3>${ctx.esc(title)}</h3>${ctx.btn(ctx, "Close", { a: "select-tile", id: "" }, "rj-link rj-secondary", { always: true })}</div>${items}</section>`;
  }

  // --- the whole map ---------------------------------------------------------------------------

  function floorBar(ctx, map, z) {
    if ((map.floors || 1) < 2) return "";
    const buttons = Array.from({ length: map.floors }, (_, i) =>
      ctx.btn(ctx, `Floor ${i + 1}`, { a: "floor", id: i }, `rj-floor${i === z ? " is-cur" : ""}`, { always: true, pressed: i === z }),
    ).join("");
    return `<div class="rj-floors" role="group" aria-label="Floor">${buttons}</div>`;
  }

  function view(ctx, readOnly) {
    const { b, s, design } = ctx;
    const map = ctx.map;
    if (!map) return `<div class="rj-card rj-nomap"><p>This run has no map.</p></div>`;
    const z = design ? 0 : s.floor || 0;
    const { w, h } = shape(map);
    // A screen with no map (a template) draws an empty grid.
    const img = map.doc ? svgOf(map, z) : `<div class="rj-maplines" style="--w:${map.width};--h:${map.length}" aria-hidden="true"></div>`;
    const cur = readOnly ? null : M.viewRound(b, s);
    // A tile has a button when something is scored on it or a flow shows blocks on it (a blue tile's visits). The
    // design preview draws exactly these, with its taps off.
    const flowed = Object.keys(map.tiles || {}).filter((k) => J.Flow.tileGroups(b, s, k).length);
    const keys = [...new Set([...M.mapRows(b).map((row) => row.tile), ...flowed])].filter((k) => tileOf(k)[2] === z);
    const layer = `${img}${cur ? frame(map, cur, z) : ""}${keys.map((k) => tileHtml(ctx, map, k, cur, readOnly)).join("")}`;
    const pop = !design && !readOnly && s.selected_row && tileOf(s.selected_row)[2] === z ? popup(ctx, s.selected_row) : "";
    const legend = design || readOnly ? "" : `<div class="rj-legend"><span>Tap a tile to score it. A tile with several things opens a list.</span>${b.league === "line" ? `<span class="rj-legend-frame">Orange frame: the stretch on show</span>` : ""}</div>`;
    return `${floorBar(ctx, map, z)}<div class="rj-mapwrap"${(map.floors || 1) > 1 ? ` style="--rj-floors:52px"` : ""}><div class="rj-mapscroll" data-cols="${map.width}" data-tile="${rect(map, 0, 0).w}"><div class="rj-map" style="aspect-ratio:${w}/${h};--ar:${(w / h).toFixed(4)}">${layer}</div></div>${pop}</div>${legend}`;
  }

  // --- after a draw -------------------------------------------------------------------------------

  // On a phone's page a tile stays at least 44 px wide: the map scrolls sideways before it shrinks below that (a tablet's
  // map and the edit view's are fitted into the tile). When the stretch on show
  // changes, a map that scrolls pans to put its frame in the middle.
  let framed = null;
  function fitMap(rootEl, ctx) {
    const on = (M.viewRound(ctx.b, ctx.s) || {}).id;
    rootEl.querySelectorAll(".rj-mapscroll").forEach((scroll) => {
      const frac = Number(scroll.dataset.tile) || 0.1;
      scroll.firstElementChild.style.minWidth = scroll.closest(".rj-grid[data-flow]") ? `${Math.ceil(44 / frac)}px` : "";
      const frame = scroll.querySelector(".rj-frame-tile");
      if (frame && on !== framed && scroll.scrollWidth > scroll.clientWidth) {
        const f = frame.getBoundingClientRect(), r = scroll.getBoundingClientRect();
        scroll.scrollLeft += f.left + f.width / 2 - (r.left + r.width / 2);
      }
    });
    framed = on;
  }

  // The open list sits under its tile (above it when there is no room), inside the map's box (the screen
  // is scaled, so a fixed bottom sheet would not stay with the screen).
  function placePopup(rootEl, ctx) {
    const pop = rootEl.querySelector(".rj-tilepop");
    if (!pop) return;
    const wrap = pop.parentElement;
    const tile = rootEl.querySelector(`[data-a="tile"][data-id="${pop.dataset.tile}"]`);
    if (!tile) return;
    const wr = wrap.getBoundingClientRect(), tr = tile.getBoundingClientRect();
    const k = wr.width / wrap.offsetWidth || 1; // the designer's frame is scaled
    const left = Math.max(0, Math.min((tr.left - wr.left) / k, wrap.offsetWidth - pop.offsetWidth));
    const below = (tr.bottom - wr.top) / k + 6;
    const above = (tr.top - wr.top) / k - pop.offsetHeight - 6;
    const fits = below + pop.offsetHeight <= wrap.offsetHeight || above < 0;
    pop.style.left = `${left}px`;
    const top = fits ? below : above;
    // a tablet's page does not scroll, so the list stays inside the map's box
    pop.style.top = `${pop.closest(".rj-grid[data-fit]") ? Math.max(0, Math.min(top, wrap.offsetHeight - pop.offsetHeight)) : top}px`;
  }

  const previous = J.afterRender;
  J.afterRender = (rootEl, ctx) => {
    if (previous) previous(rootEl, ctx);
    fitMap(rootEl, ctx);
    placePopup(rootEl, ctx);
  };

  J.maps.view = view;
  J.maps.FAKE = FAKE;
})(window);
