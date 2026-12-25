"""Linear and floating Maze tiles, and which tiles a robot can reach, computed from the walls.

A port of ``public/javascripts/admin/mapEditor/mazeLinear.js`` of the Rescue CMS
(https://github.com/robocup-junior/rcj-rescue-cms, commit b36fd4ad55fa148734f1c5bb7ad2c79ca8cad66c),
which the old CMS used to decide ``isLinear`` for its victim points. Its MIT licence applies to the
algorithm:

    The MIT License (MIT)

    Copyright (c) 2016 Fredrik Lofgren

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software
    and associated documentation files (the "Software"), to deal in the Software without
    restriction, including without limitation the rights to use, copy, modify, merge, publish,
    distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
    BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
    NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
    DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

:func:`analyse` takes a map document (:mod:`rescue.maps.format`). Which tiles count as walled on all
four sides is the **Robot may not enter** effect (``no_entry``) of the element types the map embeds,
never a type's name; the start tile always counts as walled (the CMS rule). The start tile is the
tile of the element of a type with the role ``start`` (the first one, floor by floor, when a map has
several: the checks name that mistake). A floor change (:func:`rescue.maps.grid.floor_links`) lets a
wall chain continue on the other floor.

The walk is on a lattice: tiles sit at odd x and odd y, a wall at one odd and one even coordinate, and
a post at two even ones (:func:`lattice_tile`, :func:`lattice_wall`). A **linear** tile is next to a
wall that belongs to a chain of walls joined to the outer wall; the black tiles and the start tile
count as walled on all four sides, and the start tile's four neighbours and eight diagonal wall
places seed the chain. Every other tile is floating. A tile that changes floor makes the wall at its
edge pass through to the other floor.

Where this differs from the CMS file (the results do not): the chain and the flood are walked with
a stack instead of recursion, and the cells are visited in coordinate order. The JavaScript twin in
``static/js/rescue_maze_overlay.js`` must give the same tiles; the shared fixtures in
``rescue/tests/fixtures/maze_linear.json`` hold results produced by the CMS file itself.
"""

from __future__ import annotations

from dataclasses import dataclass

from rescue.elements.schema import effect, role_tiles
from rescue.maps import grid

#: Tile positions around a wall that a wall of each direction makes linear, and the walls it passes on to
#: (offsets from the wall's x, y).
_HORIZONTAL_TILES = ((-2, -1), (0, -1), (2, -1), (-2, 1), (0, 1), (2, 1))
_HORIZONTAL_NEXT = ((2, 0), (-2, 0), (-1, -1), (-1, 1), (1, -1), (1, 1))
_VERTICAL_TILES = ((-1, -2), (-1, 0), (-1, 2), (1, -2), (1, 0), (1, 2))
_VERTICAL_NEXT = ((0, -2), (0, 2), (-1, -1), (-1, 1), (1, -1), (1, 1))
_NEIGHBOURS = ((0, -1), (1, 0), (-1, 0), (0, 1))  # top, right, left, bottom
#: Where the chain starts around the start tile: its four sides, then two wall places at each corner.
_SEEDS = (
    (-1, 0),
    (1, 0),
    (0, -1),
    (0, 1),
    (-1, -2),
    (-2, -1),
    (1, -2),
    (2, -1),
    (-1, 2),
    (-2, 1),
    (1, 2),
    (2, 1),
)


@dataclass(frozen=True)
class MazeAnalysis:
    """Tile keys (``"x,y,z"``) inside the maze: ``linear`` ones, and ``reachable`` from the start tile."""

    linear: frozenset[str]
    reachable: frozenset[str]


def lattice_tile(spot) -> tuple[int, int, int]:
    """Where a tile sits on the lattice."""
    x, y, z = spot
    return 2 * x + 1, 2 * y + 1, z


def lattice_wall(edge) -> tuple[int, int, int]:
    """Where a wall on ``edge`` (:func:`rescue.maps.grid.edge`) sits on the lattice."""
    x, y, z, side = edge
    return (2 * x + 1, 2 * y, z) if side == "north" else (2 * x, 2 * y + 1, z)


def analyse(doc: dict) -> MazeAnalysis:
    """The linear and reachable tiles of a Maze map document, as ``"x,y,z"`` tile keys (the holes
    are no tiles). Nothing can be worked out without a start tile. The effects of the types the
    document embeds decide which tiles count as walled."""
    starts = role_tiles(doc, "start")
    if not starts:
        return MazeAnalysis(frozenset(), frozenset())
    return _Maze(doc, starts[0]).run()


class _Maze:
    """The CMS's working cells: every cell a wall (``wall``) or a tile (``tile`` is its dict), plus
    the flags the walk sets (``virtual``, ``ignore``, ``floor_wall``, ``linear``)."""

    def __init__(self, doc: dict, start):
        self.width, self.length, self.height = (
            doc["size"][k] for k in ("width", "length", "floors")
        )
        self.start = lattice_tile(start)
        self.tiles = grid.tiles(doc)
        types = {t["id"]: t for t in doc["types"]}
        changes = grid.floor_links(doc)
        walled = {tuple(e["tile"]) for e in doc["elements"] if effect(types[e["type"]], "no_entry")}
        self.cells: dict[tuple[int, int, int], dict] = {
            lattice_tile(spot): {"tile": {"walled": spot in walled, "floor": changes.get(spot)}}
            for spot in self.tiles
        }
        self.cells |= {lattice_wall(edge): {"wall": True} for edge in grid.walls(doc)}

    def run(self) -> MazeAnalysis:
        self.mark_linear()
        self.flood_reachable()
        cells = [(grid.tile_key(spot), self.cells[lattice_tile(spot)]) for spot in self.tiles]
        return MazeAnalysis(
            frozenset(key for key, cell in cells if cell.get("linear")),
            frozenset(key for key, cell in cells if cell["tile"].get("reachable")),
        )

    def _outside(self, x, y, z):
        return x > self.width * 2 + 1 or y > self.length * 2 + 1 or z > self.height

    def _wall_exists(self, pos):
        cell = self.cells.get(pos)
        return bool(cell and cell.get("wall"))

    def _cell(self, pos):
        return self.cells.setdefault(pos, {})

    def mark_linear(self):
        sx, sy, sz = self.start
        for (x, y, z), cell in sorted(self.cells.items(), key=lambda item: item[0][::-1]):
            tile = cell.get("tile")
            if tile is None:
                continue
            if tile["walled"] or (x, y, z) == self.start:
                for dx, dy in _NEIGHBOURS:
                    self._cell((x + dx, y + dy, z))["virtual"] = True
            floor = tile["floor"]
            if floor is not None and floor != z:  # the wall at an elevator's edge is ignored
                for dx, dy in _NEIGHBOURS:
                    edge = (x + dx, y + dy, z)
                    solid = self._wall_exists(edge) and self._wall_exists((x + dx, y + dy, floor))
                    self._cell(edge).update(ignore=not solid, floor_wall=floor)
        stack = [(sx + dx, sy + dy, sz) for dx, dy in _SEEDS]
        while stack:
            self._visit(stack.pop(), stack)

    def _visit(self, pos, stack):
        x, y, z = pos
        if x < 0 or y < 0 or z < 0 or self._outside(x, y, z):
            return
        cell = self.cells.get(pos)
        if cell is None or cell.get("linear"):
            return
        if (cell.get("wall") or cell.get("virtual")) and not cell.get("ignore"):
            cell["linear"] = True
            self._pass_on(x, y, z, stack)
            if cell.get("wall") and cell.get("floor_wall") is not None:
                self._pass_on(x, y, cell["floor_wall"], stack)

    def _pass_on(self, x, y, z, stack):
        """The tiles at either side of a wall are linear and the walls joined to it are next."""
        if x % 2 == 1 and y % 2 == 0:
            tiles, joined = _HORIZONTAL_TILES, _HORIZONTAL_NEXT
        elif x % 2 == 0 and y % 2 == 1:
            tiles, joined = _VERTICAL_TILES, _VERTICAL_NEXT
        else:
            return
        for dx, dy in tiles:
            self._tile_linear(x + dx, y + dy, z)
        stack.extend((x + dx, y + dy, z) for dx, dy in joined)

    def _tile_linear(self, x, y, z):
        if x < 0 or y < 0 or z < 0:
            return
        cell = self._cell((x, y, z))
        cell["linear"] = True
        cell.setdefault("tile", {"walled": False, "floor": z})

    def flood_reachable(self):
        stack = [self.start]
        while stack:
            pos = stack.pop()
            x, y, z = pos
            if x < 0 or y < 0 or z < 0 or self._outside(x, y, z):
                continue
            cell = self._cell(pos)
            tile = cell.setdefault("tile", {"walled": False, "floor": None})
            if tile.get("reachable"):
                continue
            tile["reachable"] = True
            for dx, dy in _NEIGHBOURS:
                if not self._wall_exists((x + dx, y + dy, z)):
                    stack.append((x + 2 * dx, y + 2 * dy, z))
            if tile["floor"] is not None and tile["floor"] != z:
                stack.append((x, y, tile["floor"]))
