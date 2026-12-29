"""The rows a map gives a judge: Line stretches, Maze victims, the placements of element types.
Pure functions of a map document (:mod:`rescue.maps.format`); the element types are the ones the
document embeds (``doc["types"]``), never a library or a layout.

These replace the league adapters' row building (the adapters go with the old judge screens).
Row ids are stable: a stretch is ``cp:<n>`` (the n-th checkpoint) or ``last``; a Line item is
``<type or input>@x,y,z#<n>`` (the tile's n-th direction the route drives over it: a hazard scores
once per direction); a Maze placement is the element's own id (``<type>@x,y,z#<wall>``). Nothing here
names a victim marker: what a placement gives its row comes from the ``link`` values of its type, the
attributes of the placement and the option it has.
"""

from __future__ import annotations

from functools import cached_property

from rescue.elements import options as element_options
from rescue.maps import line_zone, maze_linear
from rescue.maps import model as map_model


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
    rows.append({"id": "last", "tiles": max(0, len(path) - last - 1), "checkpoint": None})
    return rows


def _tile_key(element: dict) -> str:
    return map_model.tile_key(element["tile"])


def element_facts(element_type: dict, element: dict | None) -> dict:
    """What a placement gives the row of the list it feeds, by list field name: every attribute the
    organizer set that is not a hand field of the type (a hand field never scores). With options,
    never the state (the option says it, also "not in the rules") nor what the link or the option
    gives; what is left is a victim type a placement of an "Any" type said before rescue.0011."""
    skip = {f["key"] for f in element_type["fields"]}
    if element_type.get("options"):
        skip |= {"state", *element_values(element_type, element)}
    attrs = (element or {}).get("attrs") or {}
    return {
        k: v for k, v in attrs.items() if k not in skip and isinstance(v, (str, int, float, bool))
    }


def element_values(element_type: dict, element: dict | None) -> dict:
    """What the type fixes for a placement: its link's values and those of its option."""
    option = element_options.option_of(element_type, element)
    return {
        **((element_type["link"] or {}).get("values") or {}),
        **(option["values"] if option else {}),
    }


def _no_victim(element_type: dict, element: dict) -> bool:
    option = element_options.option_of(element_type, element)
    return bool(option and option["none"])


class Placed:
    """The placements that feed each input of one map document, as rows ``{"id", "tile", "weight",
    "type", "values", "facts"}``: the placements of the types whose ``link`` names the input, plus
    (Line) the links of the tile designs on the route. A placement whose option scores nothing has
    no row (:meth:`unscored`). ``values``: :func:`element_values`;
    ``facts``: :func:`element_facts`. ``inputs``: the layout's ``inputs`` (an input with
    ``weights`` gives a placement that counts n n rows)."""

    def __init__(self, league: str, doc: dict | None, inputs: dict, *, entry: bool = False):
        self.league, self.doc, self.inputs, self.entry = league, doc or {}, inputs or {}, entry
        self.types = map_model.types(self.doc) if self.doc else {}

    @cached_property
    def _kinds(self) -> frozenset[str]:
        return maze_linear.analyse(self.doc).linear

    def tile_kind(self, tile: str) -> str | None:
        """``linear`` or ``floating`` for a tile of a Maze map (the computed ``tile`` field of a
        list); None for any other league."""
        if self.league != "maze":
            return None
        return "linear" if tile in self._kinds else "floating"

    def computed(self, field: str, tile: str):
        """The computed value of a list field the map side fills (only ``tile`` is computed)."""
        return self.tile_kind(tile) if field == "tile" else None

    @cached_property
    def _path(self) -> list[dict]:
        return map_model.line_path(self.doc, entry=self.entry)

    @cached_property
    def _zone(self) -> set[str]:
        """The Line tiles of the evacuation zone: what lies there never scores (rules 5.6.5)."""
        return {map_model.tile_key(spot) for spot in line_zone.tiles(self.doc)}

    @cached_property
    def _driven(self) -> set[str]:
        return {step["key"] for step in self._path}

    def _extra(self, element: dict) -> bool:
        """Whether a placed element off the route gets a row of its own: not on a tile the route
        drives over (those rows come from the route), not in the zone (its hazards never score), the
        zone's own entrance and exit apart (a linked one is not a hazard)."""
        key = _tile_key(element)
        if key in self._driven:
            return False
        return key not in self._zone or line_zone.is_mark(self.types[element["type"]])

    def _weight(self, input_id: str, count: int) -> int:
        return count if (self.inputs.get(input_id) or {}).get("weights") else 1

    def of_input(self, input_id: str) -> list[dict]:
        """The rows of ``input_id``, in the judge's order."""
        if not self.doc:
            return []
        if self.league == "line":
            return self._of_line(input_id)
        return [
            self._row(e, 1)
            for e in map_model.ordered(map_model.elements_for(self.doc, input_id))
            if not _no_victim(self.types[e["type"]], e)
        ]

    def unscored(self, input_id: str) -> set[str]:
        """The placements of ``input_id`` that score nothing: what a judge log holds for one (the
        option changed since) is left out, not refused."""
        return {
            e["id"]
            for e in map_model.elements_for(self.doc, input_id)
            if _no_victim(self.types[e["type"]], e)
        }

    def _row(self, element: dict, weight: int) -> dict:
        element_type = self.types[element["type"]]
        return {
            "id": element["id"],
            "tile": _tile_key(element),
            "weight": weight,
            "type": element["type"],
            "values": element_values(element_type, element),
            "facts": element_facts(element_type, element),
        }

    def _of_line(self, input_id: str) -> list[dict]:
        rows, marked = [], set()
        for step in self._path:
            for item in step["items"]:
                if item["input"] == input_id:
                    kind = self.types.get(item["type"] or "")
                    if kind and line_zone.is_mark(kind):  # a door counts once, not per direction
                        if (mark := (item["type"], step["key"])) in marked:
                            continue
                        marked.add(mark)
                    name = item["type"] or input_id
                    rows.append(
                        {
                            "id": f"{name}@{step['key']}#{item['direction']}",
                            "tile": step["key"],
                            "weight": self._weight(input_id, item["count"]),
                            "type": item["type"],
                            "values": (
                                self.types.get(item["type"] or "", {}).get("link") or {}
                            ).get("values")
                            or {},
                            "facts": {},
                        }
                    )
        for e in map_model.elements_for(self.doc, input_id):
            if self._extra(e):
                rows.append(self._row(e, self._weight(input_id, map_model.count_of(e))))
        return rows


def maze_victims(doc: dict) -> list[dict]:
    """One row per placement of a type placed on a wall (a victim) of a Maze map, in the judge's
    order: ``{"id", "tile", "wall", "type", "name", "input", "values", "state", "linear"}``. ``state`` is what the
    placement's attributes, its option or its type's link values give the ``state`` field (None when
    none does); ``linear`` whether the walls make the tile linear. A "no victim" option is none."""
    placed = Placed("maze", doc, {})
    rows = []
    for e in map_model.ordered(doc["elements"]):
        element_type = placed.types[e["type"]]
        if element_type["placement"] != "wall" or _no_victim(element_type, e):
            continue
        row = placed._row(e, 1)
        rows.append(
            {
                "id": e["id"],
                "tile": row["tile"],
                "wall": e["wall"],
                "type": e["type"],
                "name": element_type["name"],
                "input": (element_type["link"] or {}).get("input"),
                "values": row["values"],
                "state": row["values"].get("state") or row["facts"].get("state"),
                "linear": row["tile"] in placed._kinds,
            }
        )
    return rows
