"""The names the map modules share: the leagues, what Maze Entry refuses, a tile in words."""

from __future__ import annotations

LINE, MAZE = "line", "maze"
#: What a Maze entry league's map has no use for: ramps, stairs and blue tiles (and any victim), by
#: the rule set input a type links to, never its id (a duplicated ramp is a ramp).
ENTRY_REFUSED = ("in_steps", "in_ramp", "in_blue")


def feeds(element_type: dict, inputs) -> bool:
    """Whether ``element_type`` links to one of the rule set ``inputs``."""
    return (element_type["link"] or {}).get("input") in inputs


def tile_label(x: int, y: int, z: int) -> str:
    """A tile in words, counted from 1 as the builder counts: ``(column, row)``, and its floor above
    the ground floor."""
    return f"({x + 1}, {y + 1}, floor {z + 1})" if z else f"({x + 1}, {y + 1})"
