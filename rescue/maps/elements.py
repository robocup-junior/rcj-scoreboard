"""What the map placement modules share: the league names, the sentence-carrying error and a tile
key's parts. Maze maps are placed on through :mod:`rescue.maps.maze_placement`, Line maps through
:mod:`rescue.maps.line_placement`."""

from __future__ import annotations

LINE, MAZE = "line", "maze"
#: What a Maze entry league's map has no use for: ramps, stairs and blue tiles (and any victim).
ENTRY_REFUSED = ("stair", "ramp", "blue")


class PlacementError(ValueError):
    """The placement is not allowed; the message says why in the words the builder shows."""


def tile_key(x: int, y: int, z: int) -> str:
    return f"{x},{y},{z}"


def tile_label(x: int, y: int, z: int) -> str:
    """A tile in words, counted from 1 as the builder counts: ``(column, row)``, and its floor above
    the ground floor."""
    return f"({x + 1}, {y + 1}, floor {z + 1})" if z else f"({x + 1}, {y + 1})"


def parse_tile(key) -> tuple[int, int, int]:
    try:
        x, y, z = (int(part) for part in str(key).split(","))
    except ValueError:
        raise PlacementError("That is not a tile.") from None
    return x, y, z
