/*
 * Line map geometry for the Scoring page (map_view.js draws): the picture is one square per tile, row
 * by row (rescue/map_render.py), so a tile is a plain fraction of the width and the length. Draws the
 * frame round the tiles of the current stretch over the picture.
 *
 * Browser: window.RCJJudge.maps.line.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.maps = J.maps || {};
  const M = J.Model;

  const geo = {
    minPitch: 110,
    aspect: (map) => ({ w: map.width, h: map.length }),
    rect: (map, x, y) => ({ l: x / map.width, t: y / map.length, w: 1 / map.width, h: 1 / map.length }),
    anchor(map, row) {
      const [x, y] = row.tile.split(",").map(Number);
      return { x: (x + 0.5) / map.width, y: (y + 0.5) / map.length };
    },
    // The current stretch: its tiles tinted, its outer edges 4 px orange.
    overlay(ctx, map, floor) {
      const cur = M.round(ctx.b, ctx.s);
      if (!cur) return "";
      const tiles = new Set(cur.tiles.filter((t) => t.endsWith(`,${floor}`)).map((t) => t.split(",").slice(0, 2).join(",")));
      let svg = `<svg class="rj-frame" viewBox="0 0 ${map.width} ${map.length}" preserveAspectRatio="none" aria-hidden="true">`;
      tiles.forEach((key) => {
        const [x, y] = key.split(",").map(Number);
        svg += `<rect class="rj-frame-fill" x="${x}" y="${y}" width="1" height="1"/>`;
        [[0, -1, x, y, x + 1, y], [0, 1, x, y + 1, x + 1, y + 1], [-1, 0, x, y, x, y + 1], [1, 0, x + 1, y, x + 1, y + 1]].forEach(([dx, dy, x1, y1, x2, y2]) => {
          if (!tiles.has(`${x + dx},${y + dy}`)) svg += `<line class="rj-frame-edge" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" vector-effect="non-scaling-stroke"/>`;
        });
      });
      return svg + "</svg>";
    },
  };

  J.maps.line = { geo, html: (ctx) => J.maps.view(ctx, geo) };
})(window);
