"""Map item types: the things a map can carry, as a rule set names them.

A rule set lists the **map item types** its stage's maps hold (``definition["map_items"]``); a
scoring element whose ``source`` is ``{"map_items": <key>}`` scores the items of that type. The
adapters (``adapters/``) read today's map JSON into these types, and a future map builder reads the
same list as its palette. A type says where its items sit, whether one tile can hold several and
which attributes each item has; an attribute is a choice of values or a whole number, and is set by
the map or by the judge. Judge-only things (a rescue kit the robot deploys) are not map items: they
are child elements of the item they belong to. See docs/superpowers/specs/2026-12-03-rescue-rule-sets-design.md.
"""

from __future__ import annotations

WHERE = {
    "tile": "On a tile",
    "tile_edge": "On a tile edge",
    "path": "At a position along the path",
    "map": "A count for the whole map",
}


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


def type_by_key(definition: dict, key) -> dict | None:
    return next(
        (t for t in definition.get("map_items", []) if isinstance(t, dict) and t.get("key") == key),
        None,
    )


def source_type(definition: dict, source) -> dict | None:
    """The map item type an element's ``source`` scores: its own, or its parent's for a child."""
    for _ in range(8):  # a child of a child; the loop also stops a cycle
        if not isinstance(source, dict):
            return None
        if "map_items" in source:
            return type_by_key(definition, source["map_items"])
        if "children_of" not in source:
            return None
        parent = next(
            (
                e
                for e in definition.get("elements", [])
                if isinstance(e, dict) and e.get("key") == source["children_of"]
            ),
            None,
        )
        source = parent.get("source") if parent else None
    return None


def choice_attributes(item_type) -> list[dict]:
    return [a for a in (item_type or {}).get("attributes", []) if a.get("values")]


def number_attributes(item_type) -> list[dict]:
    return [a for a in (item_type or {}).get("attributes", []) if a.get("number")]


def attribute_label(definition: dict, key: str) -> str:
    for t in definition.get("map_items", []):
        for a in t["attributes"]:
            if a["key"] == key:
                return a["label"]
    return key
