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

Two entry points: :func:`analyse` takes a map document (:mod:`rescue.maps.format`: walls on tile
edges, the border implicit and round the holes) and :func:`recalculate` the CMS-shaped cells of the
old editors (a lattice, ``isLinear`` set on every tile cell). Both run the same lattice code below.
Which tiles count as walled on all four sides is the **Robot may not enter** effect (``no_entry``) of
the element types the map embeds, never a type's name; the start tile always counts as walled (the
CMS rule). The start tile is the tile of the element of a type with the role ``start`` (D86; the
first one, floor by floor, when a map has several: the checks name that mistake). A floor change
(:mod:`rescue.maps.floors`) lets a wall chain continue on the other floor.

The map is a lattice: tiles sit at odd x and odd y, a wall at one odd and one even coordinate, and
a post at two even ones. A **linear** tile is next to a wall that belongs to a chain of walls joined
to the outer wall; the black tiles and the start tile count as walled on all four sides, and the
start tile's four neighbours and eight diagonal wall places seed the chain. Every other tile is
floating. A tile that changes floor makes the wall at its edge pass through to the other floor.

Where this differs from the CMS file (the results do not): the chain and the flood are walked with
a stack instead of recursion, and the cells are visited in coordinate order, so the result does not
depend on the order the definition stores them in (a stored JSON object has none). The JavaScript
port in ``static/js/rescue_maze_linear.js`` makes the same two choices; the shared fixtures in
``rescue/tests/fixtures/maze_linear.json`` hold results produced by the CMS file itself.
"""

from __future__ import annotations

from dataclasses import dataclass

from rescue.elements.schema import effect, role_tiles
from rescue.maps import floors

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


def _walled(types: dict, flags) -> bool:
    """Whether a tile holding the element types ``flags`` counts as walled on all four sides."""
    return any(effect(types.get(f), "no_entry") for f in flags)


def recalculate(definition: dict, types: dict) -> MazeAnalysis:
    """Set ``isLinear`` on every tile cell of CMS-shaped Maze ``definition`` and return what was
    worked out. ``cells`` are keyed ``"x,y,z"`` with ``isWall`` walls and ``tile`` tiles (the
    boolean tile flags, ``changeFloorTo``), plus ``width``, ``length`` and ``height``; a tile whose
    true flag names a type of ``types`` (by id) with the ``no_entry`` effect is walled, one that
    names a type with the role ``start`` is the start tile. Without a start tile nothing can be
    worked out: no tile is linear and none is reachable. A value the cells already hold for
    ``isLinear`` is replaced.
    """
    cells = definition.get("cells") or {}
    start_pos = _lattice_start(cells, types)
    if start_pos is None:
        analysis = MazeAnalysis(frozenset(), frozenset())
    else:
        maze = _Maze(
            definition.get("width") or 1,
            definition.get("length") or 1,
            definition.get("height") or 1,
            start_pos,
        )
        maze.add_lattice(cells, types)
        analysis = maze.run()
    for key, cell in cells.items():
        if isinstance(cell, dict) and isinstance(cell.get("tile"), dict):
            cell["isLinear"] = key in analysis.linear
    return analysis


def _lattice_start(cells: dict, types: dict) -> tuple[int, int, int] | None:
    """The first tile (floor by floor, row by row) of ``cells`` whose true flag is a start type."""
    found = []
    for key, cell in cells.items():
        tile = cell.get("tile") if isinstance(cell, dict) else None
        if isinstance(tile, dict) and any(
            v is True and (types.get(k) or {}).get("role") == "start" for k, v in tile.items()
        ):
            try:
                x, y, z = (int(part) for part in str(key).split(","))
            except ValueError:
                continue
            found.append((z, y, x))
    return min(found)[::-1] if found else None


def analyse(doc: dict) -> MazeAnalysis:
    """The linear and reachable tiles of a Maze map document, as ``"x,y,z"`` tile keys (the holes
    are no tiles). Nothing can be worked out without a start tile. The effects of the types the
    document embeds decide which tiles count as walled."""
    starts = role_tiles(doc, "start")
    if not starts:
        return MazeAnalysis(frozenset(), frozenset())
    sx, sy, sz = starts[0]
    width, length, floor_count = (doc["size"][k] for k in ("width", "length", "floors"))
    maze = _Maze(width, length, floor_count, (2 * sx + 1, 2 * sy + 1, sz))
    maze.add_format(doc)
    found = maze.run()
    holes = {(x, y) for x, y in doc["holes"]}

    def own(keys) -> frozenset:
        out = set()
        for key in keys:
            x, y, z = (int(part) for part in key.split(","))
            if ((x - 1) // 2, (y - 1) // 2) not in holes:
                out.add(f"{(x - 1) // 2},{(y - 1) // 2},{z}")
        return frozenset(out)

    return MazeAnalysis(own(found.linear), own(found.reachable))


class _Maze:
    """The CMS's working cells: every cell a wall (``wall``) or a tile (``tile`` is its dict), plus
    the flags the walk sets (``virtual``, ``ignore``, ``floor_wall``, ``linear``)."""

    def __init__(self, width, length, height, start):
        self.width, self.length, self.height = width, length, height
        self.start = start
        self.cells: dict[tuple[int, int, int], dict] = {}

    def add_lattice(self, cells: dict, types: dict) -> None:
        for key, cell in cells.items():
            if not isinstance(cell, dict):
                continue
            try:
                pos = tuple(int(part) for part in str(key).split(","))
            except ValueError:
                continue
            if len(pos) != 3:
                continue
            tile = cell.get("tile")
            if isinstance(tile, dict):
                walled = _walled(types, (k for k, v in tile.items() if v is True))
                self.cells[pos] = {"tile": {"walled": walled, "floor": tile.get("changeFloorTo")}}
            elif cell.get("isWall"):
                self.cells[pos] = {"wall": True}

    def add_format(self, doc: dict) -> None:
        """Tiles at odd lattice places (none in a hole), walls on the edges between them, the border
        all round and along every hole."""
        width, length, floor_count = self.width, self.length, self.height
        types = {t["id"]: t for t in doc["types"]}
        changes = floors.floor_links(doc)
        holes = {(x, y) for x, y in doc["holes"]}
        walled = {tuple(e["tile"]) for e in doc["elements"] if effect(types[e["type"]], "no_entry")}
        for z in range(floor_count):
            for y in range(length):
                for x in range(width):
                    if (x, y) not in holes:
                        self.cells[(2 * x + 1, 2 * y + 1, z)] = {
                            "tile": {"walled": (x, y, z) in walled, "floor": changes.get((x, y, z))}
                        }
            for x in range(width):
                self.cells[(2 * x + 1, 0, z)] = {"wall": True}
                self.cells[(2 * x + 1, 2 * length, z)] = {"wall": True}
            for y in range(length):
                self.cells[(0, 2 * y + 1, z)] = {"wall": True}
                self.cells[(2 * width, 2 * y + 1, z)] = {"wall": True}
            for hx, hy in holes:  # an edge between a hole and a tile is a wall of the border
                for dx, dy in _NEIGHBOURS:
                    nx, ny = hx + dx, hy + dy
                    if 0 <= nx < width and 0 <= ny < length and (nx, ny) not in holes:
                        self.cells[(2 * hx + 1 + dx, 2 * hy + 1 + dy, z)] = {"wall": True}
        for w in doc["walls"]:
            x, y, z = w["x"], w["y"], w["z"]
            self.cells[(2 * x + 1, 2 * y, z) if w["side"] == "north" else (2 * x, 2 * y + 1, z)] = {
                "wall": True
            }

    def run(self) -> MazeAnalysis:
        self.mark_linear()
        self.flood_reachable()
        return self.result()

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

    def result(self):
        inside = [
            (pos, cell)
            for pos, cell in self.cells.items()
            if "tile" in cell and 0 < pos[0] < 2 * self.width and 0 < pos[1] < 2 * self.length
        ]
        return MazeAnalysis(
            frozenset(",".join(map(str, pos)) for pos, cell in inside if cell.get("linear")),
            frozenset(
                ",".join(map(str, pos)) for pos, cell in inside if cell["tile"].get("reachable")
            ),
        )
