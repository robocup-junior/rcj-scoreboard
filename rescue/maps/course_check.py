"""The on-field check of a map: the tiles to walk and the ticks people leave on them.

A tick is ``{"by": {"id", "name"}, "at": iso time}`` under the tile's ``"x,y,z"`` key in
``RescueMap.course_check``. Pure functions over a map document and that dict; the views save it.
"""

from __future__ import annotations

from rescue.maps import grid


def tiles(doc: dict) -> list[str]:
    """Every tile the check covers, floor by floor: a Line map's placed tiles, a Maze map's every
    square that is not a hole."""
    return [
        grid.tile_key(t) for t in (doc["tiles"] if doc["league"] == "line" else grid.tiles(doc))
    ]


def ticked(check: dict, doc: dict) -> dict[str, dict]:
    """The ticks that are on a tile of ``doc``."""
    return {key: check[key] for key in tiles(doc) if key in check}


def is_complete(check: dict, doc: dict) -> bool:
    return bool(check) and all(key in check for key in tiles(doc))


def apply(check: dict, doc: dict, keys: list[str], on: bool, by: dict, at: str) -> dict:
    """``check`` with ``keys`` ticked (by ``by``, at ``at``; a tile already ticked keeps its tick) or
    unticked. A key that is no tile of ``doc`` is a ``ValueError``."""
    known = set(tiles(doc))
    if not keys or not all(isinstance(k, str) and k in known for k in keys):
        raise ValueError("Not a tile of this map.")
    out = {k: v for k, v in check.items() if k in known}
    for key in keys:
        if not on:
            out.pop(key, None)
        else:
            out.setdefault(key, {"by": by, "at": at})
    return out
