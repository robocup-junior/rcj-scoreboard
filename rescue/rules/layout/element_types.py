"""The element types a rule set's layout starts with: what a map can hold that the rules read.

A type is data (spec D40 to D42):

* ``scored_by`` names the graph input it feeds and the field values it assigns to the row of a
  placement; None for a map-only type (Black tile, Start tile) and for every type of the standard
  set (:func:`standard_types`), which a map without a rule set draws from.
* ``attributes`` are what a placement has: each ``{key, label, kind, source, ...}``. ``kind`` is
  ``choice`` (``options``), ``number`` (``min``, ``max``, ``weights``: the judge's rows repeat per
  copy), ``tick``, ``rings`` (the rule of :mod:`rescue.maps.rings` in ``rings``, ``decides`` the
  field it gives) or ``computed``; ``source`` says who fills the value: ``map`` (the organizer),
  ``rings`` (read from the rings attribute), ``design`` (the tile design of a Line tile),
  ``computed:tile_kind`` (the linear / floating algorithm), ``judge`` (never the builder). The builder
  draws its inspector from these and knows no attribute by name.
* ``glyph`` (optional, display only) is the letter a victim marker shows on the map (Φ, Ψ, Ω).
* ``flags`` are what the algorithms read: ``virtual_wall`` (the tile counts as walled on all four
  sides for linear / floating) and ``no_entry`` (robots may not enter).
* ``store.kind`` says what a placement is: ``graphics`` (a count the tile picture carries, never
  placed), ``count`` or ``flag`` (on a tile), ``victim`` (on an edge), ``element`` (a marker the rule
  set added) or ``start``. The map format keeps every placement in ``elements``; ``store.path`` is
  where the Maze judge screen's CMS shape (``rescue.maps.legacy_editor``, deleted with it) kept it.

The map builder draws its palette from these, so a rule set that gains an input gains a placeable
element without code.
"""

from __future__ import annotations

PLACES = ("tile", "edge", "wall")
STORE_KINDS = ("graphics", "count", "flag", "victim", "element", "start")
ATTRIBUTE_KINDS = ("choice", "number", "tick", "rings", "computed")

#: Types that come from the tile picture: placed by choosing the tile, never from the palette.
GRAPHICS = "graphics"

#: The list field a computed attribute fills (the rows' ``tile`` field: linear or floating).
COMPUTED_FIELDS = {"computed:tile_kind": "tile"}

#: The cognitive target rule: ring colour -> value, the sum that gives each state, the state of any
#: other sum, and the number of rings. Maze rules 2026 and 2027 (rule 4.4.6.4).
COGNITIVE_RINGS = {
    "colours": {"K": -2, "R": -1, "Y": 0, "G": 1, "B": 2},
    "states": {"harmed": 2, "stable": 1, "unharmed": 0},
    "other": "fake",
    "count": 5,
}


def attribute(key: str, label: str, kind: str, source: str = "map", **extra) -> dict:
    return {"key": key, "label": label, "kind": kind, "source": source, **extra}


def _count(weights: bool, source: str = "map") -> dict:
    return attribute("count", "How many", "number", source, min=1, weights=weights)


TILE_KIND = attribute("tile_kind", "Linear or floating", "computed", "computed:tile_kind")
VICTIM_STATES = ("harmed", "stable", "unharmed")


def field_of(attr: dict) -> str | None:
    """The list field an attribute gives to the row of its placement, or None (the judge's)."""
    if attr.get("source") == "judge":
        return None
    return COMPUTED_FIELDS.get(attr.get("source")) or attr.get("decides") or attr.get("key")


def fields_given(element_type: dict) -> set[str]:
    """The fields of a list input's row the map side of ``element_type`` fills: the values it
    assigns and what its attributes give."""
    given = set((element_type.get("scored_by") or {}).get("values") or {})
    given |= {f for a in element_type.get("attributes") or [] if (f := field_of(a))}
    return given


def _type(
    id_,
    name,
    symbol,
    colour,
    store,
    *,
    place="tile",
    scored_by=None,
    attributes=(),
    flags=None,
    glyph="",
) -> dict:
    return {
        **({"glyph": glyph} if glyph else {}),
        "id": id_,
        "name": name,
        "symbol": symbol,
        "colour": colour,
        "place": place,
        "builtin": True,
        "store": store,
        "scored_by": scored_by,
        "enter": "map" if scored_by else None,
        "attributes": [dict(a) for a in attributes],
        "flags": dict(flags or {}),
    }


def _line_types() -> dict[str, dict]:
    return {
        "gap": _type(
            "gap",
            "Gap",
            "GAP",
            "#8a5a00",
            {"kind": GRAPHICS, "path": "tileType.gaps"},
            attributes=[_count(False, "design")],
        ),
        "speedbump": _type(
            "speedbump",
            "Speed bump",
            "SPB",
            "#6b7280",
            {"kind": "count", "path": "items.speedbumps"},
            attributes=[_count(False)],
        ),
        "intersection": _type(
            "intersection",
            "Intersection",
            "INT",
            "#2f6fb3",
            {"kind": GRAPHICS, "path": "tileType.intersections"},
            attributes=[_count(True, "design")],
        ),
        "ramp": _type(
            "ramp", "Ramp", "RMP", "#e8710a", {"kind": "flag", "path": "items.rampPoints"}
        ),
        "obstacle": _type(
            "obstacle",
            "Obstacle",
            "OBS",
            "#7c3aed",
            {"kind": "count", "path": "items.obstacles"},
            attributes=[_count(True)],
        ),
        "seesaw": _type(
            "seesaw",
            "Seesaw",
            "SSW",
            "#0f766e",
            {"kind": GRAPHICS, "path": "tileType.seesaw"},
            attributes=[_count(True, "design")],
        ),
        "checkpoint": _type(
            "checkpoint", "Checkpoint", "CP", "#15803d", {"kind": "flag", "path": "checkPoint"}
        ),
    }


def _maze_types() -> dict[str, dict]:
    def flag(id_, name, symbol, colour, **kw):
        return _type(id_, name, symbol, colour, {"kind": "flag", "path": id_}, **kw)

    def victim(id_, name, symbol, colour, attributes=(), glyph=""):
        return _type(
            id_,
            name,
            symbol,
            colour,
            {"kind": "victim"},
            place="edge",
            attributes=[*attributes, TILE_KIND],
            glyph=glyph,
        )

    state = attribute("state", "State", "choice", options=list(VICTIM_STATES))
    return {
        "checkpoint": flag("checkpoint", "Checkpoint", "CP", "#15803d"),
        "speedbump": flag("speedbump", "Speed bump", "SPB", "#6b7280"),
        "ramp": flag("ramp", "Ramp", "RMP", "#e8710a"),
        "steps": flag("steps", "Stair", "STR", "#0f766e"),
        "blue": flag("blue", "Blue tile", "BLU", "#2563eb"),
        "black": flag(
            "black", "Black tile", "BLK", "#111827", flags={"no_entry": True, "virtual_wall": True}
        ),
        # The start tile is the map's ``start``; it counts as walled on all four sides, like black.
        "start": _type(
            "start",
            "Start tile",
            "STA",
            "#0e7490",
            {"kind": "start"},
            flags={"virtual_wall": True},
        ),
        "phi": victim("phi", "PHI victim", "PHI", "#c2410c", glyph="Φ"),
        "psi": victim("psi", "PSI victim", "PSI", "#a16207", glyph="Ψ"),
        "omega": victim("omega", "OMEGA victim", "OMG", "#4d7c0f", glyph="Ω"),
        "smiley": victim("smiley", "Smiley victim", "SMI", "#b45309", [state]),
        "cognitive": victim(
            "cognitive",
            "Cognitive target",
            "COG",
            "#7c3aed",
            [
                attribute("rings", "Rings", "rings", rings=COGNITIVE_RINGS, decides="state"),
                attribute("state", "State", "choice", "rings", options=[*VICTIM_STATES, "fake"]),
            ],
        ),
    }


#: League type -> the built-in types the starter draws from (a type is only used when a graph input
#: names it; the not scored ones, Checkpoint of Line and Black tile, are always there).
BUILTIN = {"line": _line_types, "maze": _maze_types}

#: Types every map of a league can hold whether or not a rule set has them: Black tile and Start tile.
MAP_ONLY = {"line": (), "maze": ("black", "start")}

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

#: What each Maze victim kind assigns to the row of its placement (the map side of the list); the
#: rest (a letter's state, the state of a smiley or a cognitive target, the tile kind) comes from
#: the type's attributes. The first year the rules use Smileys instead of letters is
#: :data:`SMILEY_FROM`: the Maze rule set of that year starts with the Smiley and Cognitive types.
MAZE_VICTIM_VALUES = {
    "phi": {"type": "smiley", "state": "harmed"},
    "psi": {"type": "smiley", "state": "stable"},
    "omega": {"type": "smiley", "state": "unharmed"},
    "smiley": {"type": "smiley"},
    "cognitive": {"type": "other"},
}
VICTIM_KINDS = {"letters": ("phi", "psi", "omega", "cognitive"), "smiley": ("smiley", "cognitive")}
SMILEY_FROM = 2027


def victim_kinds(year) -> tuple[str, ...]:
    """The victim types the starter layout of a Maze rule set of ``year`` has."""
    smiley = isinstance(year, int) and year >= SMILEY_FROM
    return VICTIM_KINDS["smiley" if smiley else "letters"]


def standard_types(league: str) -> dict[str, dict]:
    """The standard set: every built-in type of ``league`` with no rule behind it (``scored_by``
    empty). A map with no rule set draws its palette from it (spec D47)."""
    types = BUILTIN.get(league, dict)()
    return {
        id_: {**t, "scored_by": None, "enter": None, "builtin": True} for id_, t in types.items()
    }


def types_in_force(league: str, layout_types) -> dict[str, dict]:
    """The element types a map is checked and drawn with: ``layout_types`` (the rule set's, by id
    or as a list; None: no rule set, the standard set) plus the map-only standard types the rule set
    does not define."""
    if layout_types is None:
        return standard_types(league)
    types = {t["id"]: t for t in layout_types} if isinstance(layout_types, list) else layout_types
    standard = standard_types(league)
    return {**{i: standard[i] for i in MAP_ONLY.get(league, ()) if i in standard}, **types}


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
        "attributes": [],
        "flags": {},
    }
