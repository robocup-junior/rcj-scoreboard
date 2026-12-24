"""The element types the site library starts with, as data in the schema of
:mod:`rescue.elements.schema` (spec D60, R8-1): letters and smileys are types in groups, not code.

``seed_types(league)`` gives them by id for tests, the element library's first load and the old
editors' bridge. Nothing here is read by an algorithm by name: a map embeds the types it uses.
"""

from __future__ import annotations

from rescue.elements.icons import ICONS
from rescue.elements.schema import validate_type

#: The cognitive target rule: ring colour -> value, the sum that gives each state, the state of any
#: other sum, and the number of rings. Maze rules 2026 and 2027 (rule 4.4.6.4).
COGNITIVE_RINGS = {
    "colours": {"K": -2, "R": -1, "Y": 0, "G": 1, "B": 2},
    "states": {"harmed": 2, "stable": 1, "unharmed": 0},
    "other": "fake",
    "count": 5,
}
VICTIMS_2026, VICTIMS_2027 = "Maze victims 2026", "Maze victims 2027"
MAZE_COMMON, LINE_COMMON = "Maze common", "Line common"
COUNT = {"key": "count", "label": "How many", "kind": "number", "min": 1}


def _option(id_, name, icon, *, state="", none=False):
    return {
        "id": id_,
        "name": name,
        "values": {"state": state} if state else {},
        "none": none,
        "icon": icon,
    }


def _glyph(text):
    return {"kind": "text", "value": text}


def _face(key):
    return {"kind": "svg", "value": ICONS[key]}


def _ringed(total):
    return {"kind": "rings", "sum": total}


def _victim(id_, name, group, colour, kind, options, *, glyph="", fields=()):
    return {
        "id": id_,
        "name": name,
        "group": group,
        "league": "maze",
        "icon": _glyph(glyph) if glyph else None,
        "placement": "wall",
        "colour": colour,
        "link": {"input": "in_victims", "values": {"type": kind}},
        "fields": list(fields),
        "options": options,
    }


def _object(id_, name, group, league, colour, input_id=None, **extra):
    return {
        "id": id_,
        "name": name,
        "group": group,
        "league": league,
        "placement": extra.pop("placement", "icon"),
        "colour": colour,
        "link": {"input": input_id, "values": {}} if input_id else None,
        **extra,
    }


def _maze() -> list[dict]:
    return [
        _victim(
            "phi",
            "PHI victim",
            VICTIMS_2026,
            "#c2410c",
            "smiley",
            [_option("harmed", "Harmed", _glyph("Φ"), state="harmed")],
            glyph="Φ",
        ),
        _victim(
            "psi",
            "PSI victim",
            VICTIMS_2026,
            "#a16207",
            "smiley",
            [_option("stable", "Stable", _glyph("Ψ"), state="stable")],
            glyph="Ψ",
        ),
        _victim(
            "omega",
            "OMEGA victim",
            VICTIMS_2026,
            "#4d7c0f",
            "smiley",
            [_option("unharmed", "Unharmed", _glyph("Ω"))],
            glyph="Ω",
        ),
        _victim(
            "smiley",
            "Smiley victim",
            VICTIMS_2027,
            "#b45309",
            "smiley",
            [
                _option("harmed", "Harmed", _face("face_sad"), state="harmed"),
                _option("stable", "Stable", _face("face_neutral"), state="stable"),
                _option("unharmed", "Unharmed", _face("face_happy")),
            ],
        ),
        _victim(
            "cognitive",
            "Cognitive target",
            VICTIMS_2027,
            "#7c3aed",
            "other",
            [
                _option("harmed", "Harmed", _ringed(2), state="harmed"),
                _option("stable", "Stable", _ringed(1), state="stable"),
                _option("unharmed", "Unharmed", _ringed(0)),
                _option("fake", "Fake", _ringed("other"), none=True),
            ],
            fields=[{"key": "rings", "label": "Rings", "kind": "rings", "rings": COGNITIVE_RINGS}],
        ),
        _object(
            "black",
            "Black tile",
            MAZE_COMMON,
            "maze",
            "#111827",
            placement="fill",
            effects={"no_entry": True},
        ),
        # The start is a tile type like the black one; its role is what the Maze algorithms read (D86).
        _object("start", "Start", MAZE_COMMON, "maze", "#0e7490", placement="fill", role="start"),
        _object("blue", "Blue tile", MAZE_COMMON, "maze", "#2563eb", "in_blue", placement="fill"),
        _object(
            "checkpoint",
            "Checkpoint",
            MAZE_COMMON,
            "maze",
            "#15803d",
            "in_checkpoint",
            placement="fill",
        ),
        _object("speedbump", "Speed bump", MAZE_COMMON, "maze", "#6b7280", "in_speedbump"),
        _object("ramp", "Ramp", MAZE_COMMON, "maze", "#e8710a", "in_ramp"),
        _object("stair", "Stair", MAZE_COMMON, "maze", "#0f766e", "in_steps"),
    ]


def _line() -> list[dict]:
    counted = {"fields": [COUNT]}
    return [
        _object(
            "checkpoint",
            "Checkpoint",
            LINE_COMMON,
            "line",
            "#15803d",
            effects={"ends_stretch": True},
        ),
        _object(
            "speedbump", "Speed bump", LINE_COMMON, "line", "#6b7280", "in_speedbump", **counted
        ),
        _object("obstacle", "Obstacle", LINE_COMMON, "line", "#7c3aed", "in_obstacle", **counted),
        _object("ramp", "Ramp", LINE_COMMON, "line", "#e8710a", "in_ramp"),
        _object("seesaw", "Seesaw", LINE_COMMON, "line", "#0f766e", "in_seesaw", **counted),
        # The evacuation zone is its walls plus a door in and a door out (D80, D101): the edge the
        # element sits on is the door. The effect says it is one; linking either to an input is optional.
        _object(
            "zone_entrance",
            "Evacuation zone entrance",
            LINE_COMMON,
            "line",
            "#dc2626",
            placement="wall",
            icon={"kind": "text", "value": "IN"},
            effects={"zone_entrance": True},
        ),
        _object(
            "zone_exit",
            "Evacuation zone exit",
            LINE_COMMON,
            "line",
            "#16a34a",
            "ticks1",
            placement="wall",
            icon={"kind": "text", "value": "OUT"},
            effects={"zone_exit": True},
        ),
    ]


def seed_types(league: str) -> dict[str, dict]:
    """The seed types of ``league`` by id, canonical."""
    rows = {"maze": _maze, "line": _line}.get(league, list)()
    return {t["id"]: t for t in map(validate_type, rows)}
