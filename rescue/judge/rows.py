"""The rows a map gives a judge: Line stretches, Maze victims, the placements of element types.
Pure functions of a map document (:mod:`rescue.maps.format`) and the element types in force.

These replace the league adapters' row building (the adapters go with the old judge screens).
Row ids are stable: a stretch is ``cp:<n>`` (the n-th checkpoint) or ``last``; a Line item is
``<type>@x,y,z#<n>`` (the tile's n-th direction the route drives over it: a hazard scores once per direction); a Maze placement is the
element's own id (``<type>@x,y,z#<edge>``). Nothing here names a victim marker: what a placement
gives its row comes from the attributes and values of its element type.
"""

from __future__ import annotations

from functools import cached_property

from rescue.maps import maze_linear
from rescue.maps import model as map_model
from rescue.maps.rings import rings_state
from rescue.rules.layout import element_types as et


def line_stretches(doc: dict, *, entry: bool = False) -> list[dict]:
    """One row per stretch of a Line map: ``{"id", "tiles", "checkpoint"}`` where the path between
    checkpoints is cut (``entry``: Line Entry counts one ramp per run of ramp tiles). The last row
    (``id == "last"``) is the stretch after the last checkpoint, with no checkpoint."""
    path = map_model.line_path(doc, entry=entry)
    rows, last = [], 0
    for position, step in enumerate(path):
        for item in step["items"]:
            if item["item"] == map_model.CHECKPOINT:
                rows.append(
                    {
                        "id": f"cp:{len(rows) + 1}",
                        "tiles": position - last,
                        "checkpoint": step["key"],
                    }
                )
                last = position
    rows.append({"id": "last", "tiles": len(path) - last - 1, "checkpoint": None})
    return rows


def _rule(attr: dict) -> dict:
    return attr.get("rings") or {}


def _tile_key(element: dict) -> str:
    return map_model.tile_key(element["tile"])


class Placed:
    """The placements of element types on one map document, as rows ``{"id", "tile", "weight",
    "facts"}`` (``facts``: what the placement gives its row by list field name: a choice attribute's
    value, the state its rings decide, the computed linear / floating ``tile``).

    ``types``: the element types in force (:func:`et.types_in_force`), which tell the algorithms
    (``virtual_wall``) and the attributes how to read a placement. The tile kind is only worked out
    for a type that declares a ``computed:tile_kind`` attribute."""

    def __init__(self, league: str, doc: dict | None, types: dict, *, entry: bool = False):
        self.league, self.doc, self.types, self.entry = league, doc or {}, types, entry

    @cached_property
    def _kinds(self) -> frozenset[str]:
        return maze_linear.analyse(self.doc, self.types).linear

    @cached_property
    def _path(self) -> list[dict]:
        return map_model.line_path(self.doc, entry=self.entry)

    @cached_property
    def _line(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for step in self._path:
            for item in step["items"]:
                name = item["item"]
                if name != map_model.CHECKPOINT:
                    out.setdefault(name, []).append(
                        {
                            "id": f"{name}@{step['key']}#{item['direction']}",
                            "tile": step["key"],
                            "count": item["count"],
                        }
                    )
        return out

    @cached_property
    def _not_extra(self) -> set[str]:
        """The Line tiles whose placed elements get no extra row: the evacuation zone (its hazards
        never score) and the tiles the route drives over (their rows come from the route)."""
        designs = self.doc["tile_set"]["designs"]
        zone = {map_model.tile_key(t) for t in self.doc["tiles"] if designs[t["design"]]["zone"]}
        return zone | {step["key"] for step in self._path}

    def _facts(self, element_type: dict, element: dict | None, tile: str) -> dict:
        """What the placement ``element`` (None: a Line item with no element) gives its row."""
        facts = {}
        for attr in element_type.get("attributes") or []:
            field = et.field_of(attr)
            source = attr.get("source")
            if field is None or source == "design":
                continue
            if source == "computed:tile_kind":
                if self.league == "maze":
                    facts[field] = "linear" if tile in self._kinds else "floating"
            elif attr.get("kind") == "rings":
                rings = ((element or {}).get("attrs") or {}).get(attr["key"])
                state = rings_state(rings, _rule(attr))
                facts[field] = state if state is not None else _rule(attr).get("other")
            elif source in (None, "map") and attr["key"] != "count":
                given = ((element or {}).get("attrs") or {}).get(attr["key"])
                options = attr.get("options") or []
                facts[field] = given if given is not None else (options[0] if options else None)
        return facts

    def _weight(self, element_type: dict, count: int) -> int:
        """A placement's tick rows: ``count`` when the type's count repeats the judge's row per
        copy (``weights``), else one."""
        counting = next(
            (a for a in element_type.get("attributes") or [] if a["key"] == "count"), None
        )
        return count if counting and counting.get("weights") else 1

    def of(self, element_type: dict) -> list[dict]:
        type_id = element_type["id"]
        if self.league == "line":
            return self._of_line(element_type, type_id)
        return [
            {
                "id": e["id"],
                "tile": _tile_key(e),
                "weight": 1,
                "facts": self._facts(element_type, e, _tile_key(e)),
            }
            for e in map_model.ordered(map_model.elements_of(self.doc, type_id))
        ]

    def _of_line(self, element_type: dict, type_id: str) -> list[dict]:
        rows = [
            {
                "id": r["id"],
                "tile": r["tile"],
                "weight": self._weight(element_type, r["count"]),
                "facts": {},
            }
            for r in self._line.get(type_id, [])
        ]
        for e in map_model.elements_of(self.doc, type_id):
            if _tile_key(e) not in self._not_extra:  # placed off the route: one row
                rows.append(
                    {
                        "id": e["id"],
                        "tile": _tile_key(e),
                        "weight": self._weight(element_type, map_model.count_of(e)),
                        "facts": self._facts(element_type, e, _tile_key(e)),
                    }
                )
        return rows


def maze_victims(doc: dict, types: dict) -> list[dict]:
    """One row per placement of an edge type (a victim) of a Maze map, in the judge's order:
    ``{"id", "tile", "edge", "type", "state", "linear"}``. ``state`` is what the placement's
    attributes or its type's values give the ``state`` field (None when neither does); ``linear`` whether the walls
    make the tile linear (always worked out here: the cards show it)."""
    placed = Placed("maze", doc, types)
    linear = placed._kinds
    rows = []
    for e in map_model.ordered(doc["elements"]):
        element_type = types.get(e["type"])
        if element_type is None or element_type.get("place") != "edge":
            continue
        facts = placed._facts(element_type, e, _tile_key(e))
        assigned = ((element_type.get("scored_by") or {}).get("values") or {}).get("state")
        rows.append(
            {
                "id": e["id"],
                "tile": _tile_key(e),
                "edge": e.get("edge"),
                "type": e["type"],
                # the rule set's value, else what the standard victim of that id assigns
                "state": facts.get("state")
                or assigned
                or et.MAZE_VICTIM_VALUES.get(e["type"], {}).get("state"),
                "linear": _tile_key(e) in linear,
            }
        )
    return rows
