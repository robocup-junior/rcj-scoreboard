/*
 * Maze map geometry for the Scoring page (map_view.js draws): the picture is a tile of 40 px with a
 * wall of 8 px round it (rescue/map_render.py; drawn here at twice the size, the fractions are the
 * same), so a tile starts after the wall of its column and row.
 *
 * Browser: window.RCJJudge.maps.maze.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.maps = J.maps || {};

  const TILE = 40, WALL = 8, PITCH = TILE + WALL;
  const size = (map) => ({ w: map.width * PITCH + WALL, h: map.length * PITCH + WALL });

  const geo = {
    aspect: size,
    rect(map, x, y) {
      const { w, h } = size(map);
      return { l: (WALL + x * PITCH) / w, t: (WALL + y * PITCH) / h, w: TILE / w, h: TILE / h };
    },
  };

  J.maps.maze = { geo, html: (ctx) => J.maps.view(ctx, geo) };
})(window);
