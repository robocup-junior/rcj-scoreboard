/*
 * Maze map geometry for the Scoring page (map_view.js draws): the picture is a tile of 40 px with a
 * wall of 8 px round it (rescue/map_render.py; drawn here at twice the size, the fractions are the
 * same), so a tile starts after the wall of its column and row. A victim's chip sits on its wall or
 * corner; everything else on the tile's middle.
 *
 * Browser: window.RCJJudge.maps.maze.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.maps = J.maps || {};

  const TILE = 40, WALL = 8, PITCH = TILE + WALL;
  const WALLS = { north: "n", east: "e", south: "s", west: "w", ne: "ne", se: "se", sw: "sw", nw: "nw" };
  const size = (map) => ({ w: map.width * PITCH + WALL, h: map.length * PITCH + WALL });

  const geo = {
    minPitch: 130,
    aspect: size,
    rect(map, x, y) {
      const { w, h } = size(map);
      return { l: (WALL + x * PITCH) / w, t: (WALL + y * PITCH) / h, w: TILE / w, h: TILE / h };
    },
    anchor(map, row) {
      const [x, y] = row.tile.split(",").map(Number);
      const { w, h } = size(map);
      const x0 = WALL + x * PITCH, y0 = WALL + y * PITCH;
      let px = x0 + TILE / 2, py = y0 + TILE / 2;
      const at = WALLS[row.wall || ""] || [];
      if (at.includes("n")) py = y0;
      if (at.includes("s")) py = y0 + TILE;
      if (at.includes("w")) px = x0;
      if (at.includes("e")) px = x0 + TILE;
      return { x: px / w, y: py / h };
    },
  };

  J.maps.maze = { geo, html: (ctx) => J.maps.view(ctx, geo) };
})(window);
