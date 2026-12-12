"""The rows a map gives a judge: Line stretches, Maze victims. Pure functions of a map definition.

These replace the league adapters' row building (the adapters go with the old judge screens).
Row ids are stable: a stretch is ``cp:<n>`` (the n-th checkpoint) or ``last``; a victim is
``<type>@x,y,z#<edge>``.
"""

from __future__ import annotations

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
    text, edges top, right, bottom, left): ``{"id", "tile", "edge", "type", "state", "linear"}``.
    ``type`` is the element type id (None for a legacy marker), ``state`` what its kits cap on,
    ``linear`` whether the walls make the tile linear."""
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
                    "state": state,
                    "linear": bool((cells.get(key) or {}).get("isLinear")),
                }
            )
    return rows
