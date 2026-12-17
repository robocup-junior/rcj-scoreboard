/*
 * The map of the Scoring page, shared by Line and Maze: the run's picture (rescue/map_render.py)
 * with one chip per thing the judge taps, placed by tile (and wall) over it. A league's file
 * (map_line.js, map_maze.js) gives the geometry: where a tile and a wall lie in the picture.
 *
 *   geo = {
 *     aspect(map) -> { w, h }            the picture's shape (any unit)
 *     rect(map, x, y) -> { l, t, w, h }  a tile in the picture, as fractions 0..1
 *     anchor(map, row) -> { x, y }       where a row's chip sits, as fractions (the tile centre, or
 *                                        the wall of a Maze victim)
 *     minPitch                           the smallest tile (px) that still holds chips
 *     overlay(ctx, map, floor) -> html   what the league draws over the picture (the stretch frame)
 *   }
 *
 * Chips (52 px tall, a check mark and a word) when a tile is wide enough; otherwise one tile button
 * per tile with something on it, and the tile card (renderer.js) carries the toggles. The choice is
 * made from the real width after every draw and on every resize (fitMap), so a phone gets tile
 * buttons and a tablet gets chips from the same markup. Design mode draws a grid instead of the
 * picture and one sample chip per chip of the screen.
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
  const short = (text) => String(text).replace(/[^A-Za-z0-9]/g, "").slice(0, 3);

  // The map used when the stage has none yet, so the designer can still show chips.
  const FAKE = { id: 0, name: "", width: 8, length: 5, floors: 1, rounds: [], chips: {} };

  // Where the chips of one tile sit relative to each other (several rows on a tile are offset).
  function groupByAnchor(items) {
    const groups = {};
    items.forEach((it) => {
      const k = it.at.x.toFixed(4) + "," + it.at.y.toFixed(4);
      (groups[k] = groups[k] || []).push(it);
    });
    return Object.values(groups).forEach((g) => g.forEach((it, i) => (it.o = i - (g.length - 1) / 2)));
  }

  function chipHtml(ctx, it) {
    const { row, label, on, count, other, selTile } = it;
    const pos = `left:${pct(it.at.x)};top:${pct(it.at.y)};--o:${it.o}`;
    const mark = on ? "✓" : "";
    const times = count ? `<small>×${count}</small>` : it.times > 1 ? `<small>×${it.times}</small>` : "";
    const cls = `rj-chip${on ? " is-on" : ""}${other ? " is-other" : ""}${selTile ? " is-seltile" : ""}`;
    const inner = `<span class="rj-box" aria-hidden="true">${mark}</span><span class="rj-chip-t">${ctx.esc(label)}${times}${it.sub ? `<small>${ctx.esc(it.sub)}</small>` : ""}</span><span class="rj-chip-s" aria-hidden="true">${ctx.esc(short(label))}</span>`;
    return `<button type="button" class="${cls}" style="${pos}" data-a="chip" data-id="${ctx.esc(row.id)}" data-chip="${ctx.esc(it.chip)}" aria-pressed="${on}"${ctx.ro ? " disabled" : ""}>${inner}</button>`;
  }

  function designChips(ctx, map, geo) {
    const chips = ctx.b.screen.chips;
    const cols = map.width;
    const items = chips.map((c, i) => {
      const rows = (map.chips || {})[c.id] || [];
      let at;
      if (rows.length) at = geo.anchor(map, rows[0]);
      else {
        const x = (i * 2 + 1) % cols;
        const y = 1 + 2 * Math.floor((i * 2 + 1) / cols);
        const r = geo.rect(map, x, Math.min(y, map.length - 1));
        at = { x: r.l + r.w / 2, y: r.t + r.h / 2 };
      }
      return { c, at, on: i % 2 === 0, rows };
    });
    groupByAnchor(items);
    return items.map((it) => {
      const unlinked = !it.c.link;
      const label = it.c.label || "Chip";
      const pos = `left:${pct(it.at.x)};top:${pct(it.at.y)};--o:${it.o}`;
      const sel = ctx.isSel(ctx, "chip", it.c.id);
      return `<button type="button" class="rj-chip${it.on && !unlinked ? " is-on" : ""}${unlinked ? " is-unlinked" : ""}${sel ? " is-selected" : ""}" style="${pos}"${ctx.selAttrs(ctx, "chip", it.c.id, `${label}${unlinked ? ", not linked" : ""}, map chip, change what it shows`)}><span class="rj-box" aria-hidden="true">${it.on && !unlinked ? "✓" : unlinked ? "?" : ""}</span><span class="rj-chip-t">${ctx.esc(label)}${unlinked ? "<small>Not linked</small>" : ""}</span><span class="rj-chip-s" aria-hidden="true">${ctx.esc(short(label))}</span></button>`;
    }).join("");
  }

  function gridSvg(map) {
    const w = map.width, h = map.length;
    let s = `<svg class="rj-grid" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">`;
    for (let x = 0; x <= w; x++) s += `<line x1="${x}" y1="0" x2="${x}" y2="${h}" vector-effect="non-scaling-stroke"/>`;
    for (let y = 0; y <= h; y++) s += `<line x1="0" y1="${y}" x2="${w}" y2="${y}" vector-effect="non-scaling-stroke"/>`;
    return s + "</svg>";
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
    let layer, legend = "";
    if (design) {
      layer = `${gridSvg(map)}${geo.overlay ? geo.overlay(ctx, map, z) : ""}${designChips(ctx, map, geo)}`;
    } else {
      const cur = M.round(b, s);
      const items = [];
      M.chipRows(b).forEach(({ chip, row }) => {
        const [x, y, rz] = tileOf(row.tile);
        if (rz !== z) return;
        const st = M.rowState(b, s, row);
        const fields = M.rowFields(b, row);
        const first = fields.numbers[0];
        items.push({
          row, chip, at: geo.anchor(map, row), on: st.done, label: row.name || M.chipLabel(b, chip),
          sub: "", count: first && !fields.tick ? st.values[first.key] : 0, times: row.weight,
          other: !!cur && !!row.round && row.round !== cur.id, selTile: s.selected_row === row.tile, tile: [x, y],
        });
      });
      groupByAnchor(items);
      items.forEach((it) => {
        const same = items.filter((o) => o.chip === it.chip && o.row.tile === it.row.tile);
        it.sub = same.length > 1 ? M.rowName(b, it.chip, it.row).split(" · ")[1] || "" : "";
      });
      const chipsHtml = items.map((it) => chipHtml(ctx, it)).join("");
      const byTile = {};
      items.forEach((it) => (byTile[it.row.tile] = byTile[it.row.tile] || []).push(it));
      const tiles = Object.keys(byTile).map((key) => {
        const [x, y] = tileOf(key);
        const r = geo.rect(map, x, y);
        const list = byTile[key];
        const open = list.filter((it) => !it.on).length;
        const all = list.length;
        const text = open ? open : "✓";
        const aria = `Column ${x + 1}, row ${y + 1}: ${all - open} of ${all} done`;
        return `<button type="button" class="rj-tilebtn${open ? "" : " is-on"}${s.selected_row === key ? " is-seltile" : ""}" style="left:${pct(r.l + r.w / 2)};top:${pct(r.t + r.h / 2)}" data-a="select-tile" data-id="${key}" aria-label="${aria}" aria-pressed="${s.selected_row === key}"><span aria-hidden="true">${text}</span></button>`;
      }).join("");
      const img = `<img class="rj-img" src="${ctx.esc(ctx.run.urls.map_png)}?floor=${z}" alt="The map${(map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}" draggable="false">`;
      layer = `${img}${geo.overlay ? geo.overlay(ctx, map, z) : ""}${chipsHtml}${tiles}`;
      legend = `<div class="rj-legend"><span>☐ tap = scored ✓</span>${b.league === "line" ? `<span class="rj-legend-frame">Orange frame: current stretch</span>` : ""}</div>`;
    }
    return `${floorBar(ctx, map, z)}<div class="rj-mapscroll" data-min-pitch="${geo.minPitch}" data-cols="${map.width}"><div class="rj-map" style="aspect-ratio:${w}/${h};--ar:${(w / h).toFixed(4)}">${layer}</div></div>${legend}`;
  }

  // Chips when a tile is wide enough to hold them, else one button per tile (and a scrolling map).
  const watchers = [];
  function fitMap(rootEl) {
    watchers.splice(0).forEach((o) => o.disconnect());
    rootEl.querySelectorAll(".rj-mapscroll").forEach((scroll) => {
      const cols = Number(scroll.dataset.cols) || 1;
      const min = Number(scroll.dataset.minPitch) || 84;
      const map = scroll.firstElementChild;
      const apply = () => {
        // the map is as wide as the page allows or as tall as the screen allows
        const ar = parseFloat(map.style.getPropertyValue("--ar")) || 1.6;
        const room = Math.min(scroll.clientWidth - 16, (root.innerHeight - 300) * ar);
        const dots = room / cols < min && !rootEl.querySelector(".rj-design");
        scroll.classList.toggle("rj-dotmode", dots);
        map.style.minWidth = dots ? `${cols * 56}px` : "";
      };
      apply();
      if (root.ResizeObserver) {
        const o = new ResizeObserver(apply);
        o.observe(scroll);
        watchers.push(o);
      }
    });
  }

  const previous = J.afterRender;
  J.afterRender = (rootEl, ctx) => {
    if (previous) previous(rootEl, ctx);
    fitMap(rootEl);
  };

  J.maps.view = view;
  J.maps.FAKE = FAKE;
})(window);
