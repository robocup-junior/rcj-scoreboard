"""The rows a map gives a judge: Line stretches, Maze victims. Pure functions of a map definition.

These replace the league adapters' row building (the adapters go with the old judge screens).
Row ids are stable: a stretch is ``cp:<n>`` (the n-th checkpoint) or ``last``; a victim is
``<type>@x,y,z#<edge>``.
"""

from __future__ import annotations

from functools import cached_property

from rescue.constants import RESCUE_MAZE_VICTIM_EDGES
from rescue.forms import cognitive_ring_status
from rescue.rules.adapters.line import build_line_path_tiles
from rescue.rules.adapters.maze import ordered_scoring_tiles

#: Maze victim marker on a tile edge -> the element type id of the starter layout.
VICTIM_TYPES = {"PHI": "phi", "PSI": "psi", "OMEGA": "omega", "Cognitive": "cognitive"}
_STATE = {"phi": "harmed", "psi": "stable", "omega": "unharmed"}


def line_stretches(definition: dict, *, entry: bool = False) -> list[dict]:
    """One row per stretch of a normalized Line map: ``{"id", "tiles", "checkpoint"}`` where the
    path between checkpoints is cut (``entry``: Line Entry counts one ramp per run of ramp tiles).
    The last row (``id == "last"``) is the stretch after the last checkpoint, with no checkpoint."""
    path = build_line_path_tiles(definition, entry_rules=entry)
    rows, last = [], 0
    for position, step in enumerate(path):
        for item in step["items"]:
            if item["item"] == "checkpoint":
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


def maze_victims(definition: dict) -> list[dict]:
    """One row per victim marker of a normalized Maze map, in the scoring order (tiles by cell key
    text, edges top, right, bottom, left): ``{"id", "tile", "edge", "type", "marker", "state",
    "linear"}``. ``type`` is the starter's element type id (None for a legacy marker), ``marker``
    the stored marker, ``state`` what its kits cap on, ``linear`` whether the walls make the tile
    linear."""
    cells = definition.get("cells") or {}
    rows = []
    for key, tile in ordered_scoring_tiles(definition):
        victims = tile.get("victims") or {}
        targets = tile.get("cognitiveTargets") or {}
        for edge in RESCUE_MAZE_VICTIM_EDGES:
            marker = victims.get(edge, "None")
            if marker == "None":
                continue
            type_id = VICTIM_TYPES.get(marker)
            rings = (targets.get(edge) or {}).get("rings")
            state = (
                cognitive_ring_status(rings or {})
                if type_id == "cognitive"
                else _STATE.get(type_id, "unharmed")
            )
            rows.append(
                {
                    "id": f"{type_id or marker.lower()}@{key}#{edge}",
                    "tile": key,
                    "edge": edge,
                    "type": type_id,
                    "marker": marker,
                    "state": state,
                    "linear": bool((cells.get(key) or {}).get("isLinear")),
                }
            )
    return rows


#: Line items that count once per copy on a tile (a gap or speed bump counts once per tile).
WEIGHTED = frozenset({"intersection", "ramp", "obstacle", "seesaw"})


def line_items(definition: dict, *, entry: bool = False) -> dict[str, list[dict]]:
    """Built-in Line items by type id, one row per path position (a tile the path crosses twice has
    two rows) in path order: ``{"id": "<type>@x,y,z#<visit>", "tile", "weight"}``. ``weight`` is the
    number of ticks one mark is worth. Checkpoints are not here: they cut :func:`line_stretches`."""
    out: dict[str, list[dict]] = {}
    visits: dict[str, int] = {}
    for step in build_line_path_tiles(definition, entry_rules=entry):
        key = step["key"]
        if key is None:
            continue
        visit = visits[key] = visits.get(key, -1) + 1
        for item in step["items"]:
            name = item["item"]
            if name != "checkpoint":
                weight = item["count"] if name in WEIGHTED else 1
                out.setdefault(name, []).append(
                    {"id": f"{name}@{key}#{visit}", "tile": key, "weight": weight, "facts": {}}
                )
    return out


class Placed:
    """The placements of element types on one normalized map, as rows ``{"id", "tile", "weight",
    "facts"}`` (``facts``: what the map says about the row: Maze ``tile`` linear / floating and a
    victim's ``state``). Built-in kinds are read from the CMS tile fields, as their ``store`` says
    (Line items from the path, Maze flags and victim markers from the cells); the types an
    organizer added from ``definition.elements``."""

    def __init__(self, league: str, definition: dict, *, entry: bool = False):
        self.league, self.definition, self.entry = league, definition or {}, entry

    @cached_property
    def _line(self):
        return line_items(self.definition, entry=self.entry)

    @cached_property
    def _victims(self):
        return maze_victims(self.definition)

    def _tile_kind(self, key: str) -> dict:
        cell = (self.definition.get("cells") or {}).get(key)
        return {"tile": "linear" if (cell or {}).get("isLinear") else "floating"} if cell else {}

    def of(self, element_type: dict) -> list[dict]:
        store, type_id = element_type.get("store") or {}, element_type["id"]
        kind = store.get("kind")
        if kind == "element":
            return [
                {
                    "id": e["id"],
                    "tile": e.get("tile"),
                    "weight": 1,
                    "facts": self._tile_kind(e.get("tile")),
                }
                for e in self.definition.get("elements") or []
                if isinstance(e, dict) and e.get("type") == type_id and isinstance(e.get("id"), str)
            ]
        if self.league == "line":
            return self._line.get(type_id, []) if kind in ("graphics", "count", "flag") else []
        if kind == "victim":
            return [
                {
                    "id": r["id"],
                    "tile": r["tile"],
                    "weight": 1,
                    "facts": {"tile": "linear" if r["linear"] else "floating", "state": r["state"]},
                }
                for r in self._victims
                if r["marker"] == store.get("value")
            ]
        if kind == "flag":
            return [
                {
                    "id": f"{type_id}@{key}#0",
                    "tile": key,
                    "weight": 1,
                    "facts": self._tile_kind(key),
                }
                for key, tile in ordered_scoring_tiles(self.definition)
                if tile.get(store.get("path"))
            ]
        return []
