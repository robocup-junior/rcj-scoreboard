"""The element types a rule set's layout starts with: what a map can hold that the rules read.

A type is data: ``scored_by`` names the graph input it feeds (and the field values it assigns to the
row of a placement), ``store`` says where a placement lives on a map. Built-in kinds keep the CMS
map fields (a ramp is ``tile.items.rampPoints``); a type with ``store.kind == "element"`` is
placed in ``definition.elements``. The map builder draws its palette from these, so a rule set
that gains an input gains a placeable element without code.
"""

from __future__ import annotations

PLACES = ("tile", "edge", "wall")
STORE_KINDS = ("graphics", "count", "flag", "victim", "element")

#: Types that come from the tile picture: placed by choosing the tile, never from the palette.
GRAPHICS = "graphics"


def _type(id_, name, symbol, colour, store, *, place="tile", scored_by=None, **flags) -> dict:
    return {
        "id": id_,
        "name": name,
        "symbol": symbol,
        "colour": colour,
        "place": place,
        "builtin": True,
        "store": store,
        "scored_by": scored_by,
        "enter": "map" if scored_by else None,
        **flags,
    }


def _line_types() -> dict[str, dict]:
    return {
        "gap": _type("gap", "Gap", "GAP", "#8a5a00", {"kind": GRAPHICS, "path": "tileType.gaps"}),
        "speedbump": _type(
            "speedbump",
            "Speed bump",
            "SPB",
            "#6b7280",
            {"kind": "count", "path": "items.speedbumps"},
        ),
        "intersection": _type(
            "intersection",
            "Intersection",
            "INT",
            "#2f6fb3",
            {"kind": GRAPHICS, "path": "tileType.intersections"},
        ),
        "ramp": _type(
            "ramp", "Ramp", "RMP", "#e8710a", {"kind": "flag", "path": "items.rampPoints"}
        ),
        "obstacle": _type(
            "obstacle", "Obstacle", "OBS", "#7c3aed", {"kind": "count", "path": "items.obstacles"}
        ),
        "seesaw": _type(
            "seesaw", "Seesaw", "SSW", "#0f766e", {"kind": GRAPHICS, "path": "tileType.seesaw"}
        ),
        "checkpoint": _type(
            "checkpoint", "Checkpoint", "CP", "#15803d", {"kind": "flag", "path": "checkPoint"}
        ),
    }


def _maze_types() -> dict[str, dict]:
    def flag(id_, name, symbol, colour, **kw):
        return _type(id_, name, symbol, colour, {"kind": "flag", "path": kw.pop("path", id_)}, **kw)

    def victim(id_, name, symbol, colour, value):
        return _type(id_, name, symbol, colour, {"kind": "victim", "value": value}, place="edge")

    return {
        "checkpoint": flag("checkpoint", "Checkpoint", "CP", "#15803d"),
        "speedbump": flag("speedbump", "Speed bump", "SPB", "#6b7280"),
        "ramp": flag("ramp", "Ramp", "RMP", "#e8710a"),
        "steps": flag("steps", "Stair", "STR", "#0f766e"),
        "blue": flag("blue", "Blue tile", "BLU", "#2563eb"),
        "black": flag("black", "Black tile", "BLK", "#111827", no_entry=True, virtual_wall=True),
        "phi": victim("phi", "PHI victim", "PHI", "#c2410c", "PHI"),
        "psi": victim("psi", "PSI victim", "PSI", "#a16207", "PSI"),
        "omega": victim("omega", "OMEGA victim", "OMG", "#4d7c0f", "OMEGA"),
        "cognitive": victim("cognitive", "Cognitive target", "COG", "#7c3aed", "Cognitive"),
    }


#: League type -> the built-in types the starter draws from (a type is only used when a graph input
#: names it; the not scored ones, Checkpoint of Line and Black tile, are always there).
BUILTIN = {"line": _line_types, "maze": _maze_types}

#: Bind -> built-in type id (one type per ticks input).
TICKS_BINDS = {
    "line.items.gap": "gap",
    "line.items.speedbump": "speedbump",
    "line.items.intersection": "intersection",
    "line.items.ramp": "ramp",
    "line.items.obstacle": "obstacle",
    "line.items.seesaw": "seesaw",
    "maze.items.checkpoint": "checkpoint",
    "maze.items.speedbump": "speedbump",
    "maze.items.ramp": "ramp",
    "maze.items.steps": "steps",
}

#: What each Maze victim kind assigns to the row of its placement (the map side of the list).
#: The rings of a cognitive target decide its state, so it assigns only the type.
MAZE_VICTIM_VALUES = {
    "phi": {"type": "smiley", "state": "harmed"},
    "psi": {"type": "smiley", "state": "stable"},
    "omega": {"type": "smiley", "state": "unharmed"},
    "cognitive": {"type": "other"},
}


#: Fields the map works out per placement rather than the type assigning them (the state of a
#: cognitive target comes from its rings).
MAZE_COMPUTED = {"cognitive": ("state",)}


def in_palette(element_type: dict) -> bool:
    """Whether a host can place this type from the map builder's palette."""
    return (element_type.get("store") or {}).get("kind") != GRAPHICS


def marker(node: dict) -> dict:
    """A type for a ``ticks`` input no built-in kind fills: a marker the organizer places on tiles."""
    label = str(node.get("label") or node["id"])
    letters = "".join(c for c in label.upper() if c.isalnum())[:3] or "MRK"
    return {
        "id": f"marker_{node['id']}",
        "name": label,
        "symbol": letters,
        "colour": "#a8740a",
        "place": "tile",
        "builtin": False,
        "store": {"kind": "element"},
        "scored_by": {"input": node["id"]},
        "enter": "map",
    }
