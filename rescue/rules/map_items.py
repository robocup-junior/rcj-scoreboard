"""Map item types: the things a league's maps can carry. The graph editor offers them as the
``mapItem`` choices of a node (see ``graph/fields.py``)."""

from __future__ import annotations


def _t(key, label, where="tile", repeats=False, attributes=()):
    return {
        "key": key,
        "label": label,
        "where": where,
        "repeats": repeats,
        "attributes": list(attributes),
    }


def _choice(key, label, values, set_by="map"):
    return {
        "key": key,
        "label": label,
        "set_by": set_by,
        "values": [{"key": k, "label": v} for k, v in values],
    }


def _number(key, label, set_by="map"):
    return {"key": key, "label": label, "set_by": set_by, "number": True}


#: The types today's maps carry, by league: the library's rule sets list these.
LINE = [
    _t("gap", "Gap", repeats=True),
    _t("speedbump", "Speed bump", repeats=True),
    _t("intersection", "Intersection", repeats=True),
    _t("ramp", "Ramp"),
    _t("obstacle", "Obstacle", repeats=True),
    _t("seesaw", "Seesaw", repeats=True),
    _t("checkpoint", "Checkpoint", where="path"),
    _t("live_victims", "Live victims", where="map"),
    _t("dead_victims", "Dead victims", where="map"),
]
MAZE = [
    _t("checkpoint", "Checkpoint"),
    _t("speedbump", "Speed bump"),
    _t("ramp", "Ramp"),
    _t("steps", "Steps"),
    _t("blue", "Blue tile"),
    _t(
        "victim",
        "Victim",
        where="tile_edge",
        repeats=True,
        attributes=[
            _choice(
                "victim_class",
                "Victim type",
                [("letter", "Letter victim"), ("other", "Cognitive or coloured victim")],
            ),
            _number("kits_allowed", "Rescue kits allowed"),
            _choice(
                "tile_class",
                "Tile type",
                [("linear", "Linear tile"), ("floating", "Floating tile")],
                set_by="judge",
            ),
        ],
    ),
]
BY_LEAGUE = {"line": LINE, "maze": MAZE, "simulation": []}


def default_types(league_type: str) -> list[dict]:
    """A fresh copy of the types of ``league_type``'s maps."""
    return [
        {**t, "attributes": [{**a} for a in t["attributes"]]}
        for t in BY_LEAGUE.get(league_type, [])
    ]
