"""The grid of a map document (:mod:`rescue.maps.format`): the sides of a tile, the one name of every
edge, tile keys, and where the tiles, the walls and the floor changes are.

A **spot** is a tile's ``(x, y, z)``. An **edge** is ``(x, y, z, "north" | "west")``: the edge above
or left of the tile at (x, y), so the edge between two tiles has one name whichever tile asks.
"""

from __future__ import annotations

from rescue.elements.schema import FLOOR_CHANGE

SIDES = ("north", "east", "south", "west")
CORNERS = ("ne", "se", "sw", "nw")
#: The way out of a tile through a side (y grows downwards).
STEP = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
OPPOSITE = {"north": "south", "east": "west", "south": "north", "west": "east"}


def tile_key(spot) -> str:
    """``"x,y,z"`` of a spot (a sequence, or a dict with x, y and z)."""
    if isinstance(spot, dict):
        spot = (spot["x"], spot["y"], spot["z"])
    return ",".join(map(str, spot))


def parse_tile(key: str) -> tuple[int, int, int]:
    """The spot of a tile key."""
    x, y, z = (int(part) for part in key.split(","))
    return x, y, z


def step(spot, side: str) -> tuple[int, int, int]:
    """The spot across the edge ``side`` of ``spot`` (it may lie outside the map)."""
    x, y, z = spot
    dx, dy = STEP[side]
    return x + dx, y + dy, z


def edge(spot, side: str) -> tuple[int, int, int, str]:
    """The name of the edge ``side`` of ``spot``."""
    if side in ("north", "west"):
        return (*spot, side)
    return (*step(spot, side), OPPOSITE[side])


def tiles(doc: dict) -> list[tuple[int, int, int]]:
    """Every spot of the map that is no hole, floor by floor, row by row."""
    size, holes = doc["size"], {tuple(h) for h in doc["holes"]}
    return [
        (x, y, z)
        for z in range(size["floors"])
        for y in range(size["length"])
        for x in range(size["width"])
        if (x, y) not in holes
    ]


def border(doc: dict) -> dict[tuple[int, int, int, str], None]:
    """The edges of the implicit outer wall, floor by floor: round the map, and between a hole and a
    tile."""
    width, length = doc["size"]["width"], doc["size"]["length"]
    holes = {tuple(h) for h in doc["holes"]}
    found = []
    for z in range(doc["size"]["floors"]):
        for x in range(width):
            found += [(x, 0, z, "north"), (x, length, z, "north")]
        for y in range(length):
            found += [(0, y, z, "west"), (width, y, z, "west")]
        for hole in holes:
            for side in SIDES:
                x, y, _ = step((*hole, z), side)
                if 0 <= x < width and 0 <= y < length and (x, y) not in holes:
                    found.append(edge((*hole, z), side))
    return dict.fromkeys(found)


def walls(doc: dict) -> dict[tuple[int, int, int, str], None]:
    """Every edge a robot cannot cross: the :func:`border`, then the drawn walls."""
    return border(doc) | {(w["x"], w["y"], w["z"], w["side"]): None for w in doc["walls"]}


def floor_links(doc: dict) -> dict[tuple[int, int, int], int]:
    """``{spot: floor}``: every tile that changes floor and the floor it leads to. The built-in
    ``floor_change`` element sits on the source floor; the same x, y on its target floor
    (``attrs.to``) is its partner, which is never stored and leads back unless that tile has a floor
    change of its own."""
    own = {tuple(e["tile"]): e["attrs"]["to"] for e in doc["elements"] if e["type"] == FLOOR_CHANGE}
    links = dict(own)
    for (x, y, z), to in own.items():
        links.setdefault((x, y, to), z)
    return links
