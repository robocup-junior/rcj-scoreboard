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
      // Boxes, not an SVG: WebKit paints a stretched SVG with non-scaling strokes over the picture.
      let html = "";
      tiles.forEach((key) => {
        const [x, y] = key.split(",").map(Number);
        const edges = [[0, -1, "top"], [0, 1, "bottom"], [-1, 0, "left"], [1, 0, "right"]]
          .filter(([dx, dy]) => !tiles.has(`${x + dx},${y + dy}`))
          .map(([, , side]) => `border-${side}-width:4px`)
          .join(";");
        html += `<div class="rj-frame-tile" aria-hidden="true" style="left:${(x / map.width) * 100}%;top:${(y / map.length) * 100}%;width:${100 / map.width}%;height:${100 / map.length}%;${edges}"></div>`;
      });
      return html;
    },
  };

  J.maps.line = { geo, html: (ctx) => J.maps.view(ctx, geo) };
})(window);
