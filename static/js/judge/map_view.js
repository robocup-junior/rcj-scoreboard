/*
 * The map of the Scoring page, shared by Line and Maze: the run's picture (rescue/map_render.py) with
 * one tap target per tile that holds something to score. A league's file (map_line.js, map_maze.js)
 * gives the geometry: where a tile lies in the picture.
 *
 *   geo = {
 *     aspect(map) -> { w, h }            the picture's shape (any unit)
 *     rect(map, x, y) -> { l, t, w, h }  a tile in the picture, as fractions 0..1
 *     overlay(ctx, map, floor) -> html   what the league draws over the picture (the stretch frame)
 *   }
 *
 * What a tap does (Model.tap, "tile"): a tile with one plain yes/no row is scored by the tap and shows
 * a check mark (tap again takes it back); any other tile (several rows, one element passed in two
 * directions, a row with numbers or fields such as a blue tile's visits or a victim's entry) opens a
 * small list anchored to the tile (a bottom sheet on a phone) with one row per element and direction:
 * a check box, and a stepper for each number. The tile shows ticked/total (e.g. "2/3 ✓") and the
 * count entered. Tiles are real buttons: Enter and Space tap, Esc closes the list and gives the tile
 * the focus back (renderer.js). The design preview draws a sample tile per chip and no taps.
 *
 * Browser: window.RCJJudge.maps.view.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.maps = J.maps || {};
  const M = J.Model;

  const pct = (f) => `${(f * 100).toFixed(3)}%`;
  const tileOf = (key) => key.split(",").map(Number);

  // The map used when the stage has none yet, so the designer can still show tiles.
  const FAKE = { id: 0, name: "", width: 8, length: 5, floors: 1, rounds: [], chips: {} };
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

  function tileLabel(ctx, key, sum) {
    const [x, y, z] = tileOf(key);
    const names = sum.rows.map(({ chip, row }) => M.rowName(ctx.b, chip, row)).join(", ") || "Tile";
    const where = `column ${x + 1}, row ${y + 1}${(ctx.map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}`;
    const state = sum.lone ? (sum.done ? "scored" : "not scored") : badge(sum).join(", ") || "nothing yet";
    return `${names}, ${where}: ${state}${sum.lone ? ", tap to change" : ", tap to open"}`;
  }

  function tileHtml(ctx, geo, map, key, cur) {
    const { b, s } = ctx;
    const [x, y] = tileOf(key);
    const r = geo.rect(map, x, y);
    const sum = M.tileSummary(b, s, key);
    const all = sum.ticks > 0 && sum.done === sum.ticks;
    const other = !!cur && sum.rows.length > 0 && sum.rows.every(({ row }) => row.round && row.round !== cur.id);
    const open = s.selected_row === key;
    const cls = `rj-maptile${all ? " is-on" : ""}${other ? " is-other" : ""}${open ? " is-seltile" : ""}`;
    const pos = `left:${pct(r.l)};top:${pct(r.t)};width:${pct(r.w)};height:${pct(r.h)}`;
    const mark = sum.lone ? `<span class="rj-box" aria-hidden="true">${all ? "✓" : ""}</span>` : (badge(sum).length ? badge(sum) : ["+"]).map((p) => `<span class="rj-badge" aria-hidden="true">${ctx.esc(p)}</span>`).join("");
    const state = sum.lone ? ` aria-pressed="${all}"` : ` aria-haspopup="dialog" aria-expanded="${open}"`;
    return `<button type="button" class="${cls}" style="${pos}" data-a="tile" data-id="${key}" aria-label="${ctx.esc(tileLabel(ctx, key, sum))}"${state}${ctx.ro || ctx.design ? " disabled" : ""}>${mark}</button>`;
  }

  // --- the list of a tile ---------------------------------------------------------------------------

  // The name of a row with the way the route passes the tile (an arrow) when one element is on it twice.
  function rowTitle(ctx, chip, row, same) {
    const name = ctx.esc(M.rowName(ctx.b, chip, row));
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
    const items = sum.rows.map(({ chip, row }) => {
      const st = M.rowState(b, s, row);
      const f = { ...M.rowFields(b, row) };
      f.numbers = f.numbers.filter((n) => !claimed.has(`${row.id}.${n.key}`));
      if (f.kind === "list" && !f.tick && !f.numbers.length) return "";
      const same = sum.rows.filter((o) => o.chip === chip).length;
      const title = rowTitle(ctx, chip, row, same);
      const toggle = f.kind === "ticks" || f.tick
        ? ctx.btn(ctx, `<span class="rj-box" aria-hidden="true">${st.done ? "✓" : ""}</span> ${title}`, { a: "row", id: row.id, chip }, `rj-toggle ${st.done ? "is-on" : ""}`, { pressed: st.done, aria: `${M.rowName(b, chip, row)}: ${st.done ? "scored" : "not scored"}` })
        : `<div class="rj-label">${title}</div>`;
      const steps = f.numbers.map((n) => {
        const v = st.values[n.key];
        const act = (op) => ({ a: "row-step", id: row.id, chip, key: n.key, d: op === "inc" ? 1 : -1 });
        return `<div class="rj-row rj-between"><span>${ctx.esc(n.label)}</span>${J.util.stepper(ctx, n.label, v, { min: n.min || 0, max: n.max == null ? null : n.max }, act, true)}</div>`;
      }).join("");
      return `<div class="rj-tile-row">${toggle}${steps}</div>`;
    }).join("") + J.blocks.tileGroupsHtml(ctx, sel);
    const title = `Column ${x + 1}, row ${y + 1}${(ctx.map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}`;
    return `<section class="rj-tilepop" role="dialog" aria-label="${ctx.esc(title)}" data-tile="${sel}"><div class="rj-row rj-between"><h3>${ctx.esc(title)}</h3>${ctx.btn(ctx, "Close", { a: "select-tile", id: "" }, "rj-link rj-secondary", { always: true })}</div>${items}</section>`;
  }

  // --- the design preview ---------------------------------------------------------------------------

  // One sample tile per chip of the screen that has no row on the map (a chip the map does not hold, or one linked to
  // nothing), on the next free tile; the chips with rows are drawn on their own tiles, as the judge's page does.
  function designTiles(ctx, map, geo, taken) {
    const chips = ctx.b.screen.chips;
    const cols = map.width;
    const used = new Set(taken.map((k) => k.split(",").slice(0, 2).join(",")));
    return chips.map((c, i) => {
      if (((map.chips || {})[c.id] || []).length) return "";
      let x = (i * 2 + 1) % cols, y = Math.min(1 + 2 * Math.floor((i * 2 + 1) / cols), map.length - 1);
      // the next free tile, row by row (a map with fewer tiles than chips ends the search: the samples overlap)
      for (let left = cols * map.length; used.has(`${x},${y}`) && left > 0; left--) {
        x += 1;
        if (x >= cols) { x = 0; y = (y + 1) % map.length; }
      }
      used.add(`${x},${y}`);
      const r = geo.rect(map, x, y);
      const unlinked = !c.link && !ctx.library;
      const on = i % 2 === 0 && !unlinked;
      return `<span class="rj-maptile${on ? " is-on" : ""}${unlinked ? " is-unlinked" : ""}" style="left:${pct(r.l)};top:${pct(r.t)};width:${pct(r.w)};height:${pct(r.h)}"><span class="rj-box" aria-hidden="true">${on ? "✓" : unlinked ? "?" : ""}</span><span class="rj-maptile-t">${ctx.esc(c.label || "Tile")}</span></span>`;
    }).join("");
  }

  function floorBar(ctx, map, z) {
    if ((map.floors || 1) < 2) return "";
    const buttons = Array.from({ length: map.floors }, (_, i) =>
      ctx.btn(ctx, `Floor ${i + 1}`, { a: "floor", id: i }, `rj-floor${i === z ? " is-cur" : ""}`, { always: true, pressed: i === z }),
    ).join("");
    return `<div class="rj-floors" role="group" aria-label="Floor">${buttons}</div>`;
  }

  function view(ctx, geo) {
    const { b, s, design } = ctx;
    const map = ctx.map;
    const z = design ? 0 : s.floor || 0;
    const { w, h } = geo.aspect(map);
    const overlay = geo.overlay ? geo.overlay(ctx, map, z) : "";
    const lines = `<div class="rj-maplines" style="--w:${map.width};--h:${map.length}" aria-hidden="true"></div>`;
    // The picture the map builder draws: the run's own on the judge's page, the map's (the designer's pick) in a frame.
    const png = ctx.run.urls.map_png || map.png;
    const img = png ? `<img class="rj-img" src="${ctx.esc(png)}${png.includes("?") ? "&" : "?"}floor=${z}" alt="The map${(map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}" draggable="false">` : lines;
    let layer, pop = "";
    const cur = M.viewRound(b, s);
    // A tile has a button when something is scored on it or a flow shows blocks on it (a blue tile's visits). The
    // design preview draws the same tiles where the map has them (its taps are off), then a sample for each chip the map lacks.
    const flowed = Object.keys((map && map.tiles) || {}).filter((k) => J.Flow.tileGroups(b, s, k).length);
    const keys = [...new Set([...M.chipRows(b).map((x) => x.row.tile), ...flowed])].filter((k) => tileOf(k)[2] === z);
    layer = `${img}${overlay}${keys.map((k) => tileHtml(ctx, geo, map, k, cur)).join("")}${design ? designTiles(ctx, map, geo, keys) : ""}`;
    if (!design && s.selected_row && tileOf(s.selected_row)[2] === z) pop = popup(ctx, s.selected_row);
    const legend = design ? "" : `<div class="rj-legend"><span>Tap a tile to score it. A tile with several things opens a list.</span>${b.league === "line" ? `<span class="rj-legend-frame">Orange frame: the stretch on show</span>` : ""}</div>`;
    return `${floorBar(ctx, map, z)}<div class="rj-mapwrap"><div class="rj-mapscroll" data-cols="${map.width}" data-tile="${geo.rect(map, 0, 0).w}"><div class="rj-map" style="aspect-ratio:${w}/${h};--ar:${(w / h).toFixed(4)}">${layer}</div></div>${pop}</div>${legend}`;
  }

  // --- after a draw -------------------------------------------------------------------------------

  // A tile stays at least 44 px wide: the map scrolls sideways before it shrinks below that. When the stretch on show
  // changes, a map that scrolls pans to put its frame in the middle.
  let framed = null;
  function fitMap(rootEl, ctx) {
    const on = (M.viewRound(ctx.b, ctx.s) || {}).id;
    rootEl.querySelectorAll(".rj-mapscroll").forEach((scroll) => {
      const frac = Number(scroll.dataset.tile) || 0.1;
      scroll.firstElementChild.style.minWidth = `${Math.ceil(44 / frac)}px`;
      const frame = scroll.querySelector(".rj-frame-tile");
      if (frame && on !== framed && scroll.scrollWidth > scroll.clientWidth) {
        const f = frame.getBoundingClientRect(), r = scroll.getBoundingClientRect();
        scroll.scrollLeft += f.left + f.width / 2 - (r.left + r.width / 2);
      }
    });
    framed = on;
  }

  // The open list sits under its tile (above it when there is no room), inside the map's box; on a
  // phone CSS makes it a bottom sheet.
  function placePopup(rootEl, ctx) {
    const pop = rootEl.querySelector(".rj-tilepop");
    if (!pop || ctx.device === "phone") return;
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
    pop.style.top = `${fits ? below : above}px`;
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
