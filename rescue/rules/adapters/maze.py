"""Rescue Maze: the map and the judge's payload as values for the graph's binds.

Canonical order: tiles by cell key (as text), victims by edge top, right, bottom, left. The
rescue kit limit of the whole run is applied in this order. A victim is on a linear or a floating
tile as the map's walls say (``rescue.maps.maze_linear``), never as the judge marks.
"""

from __future__ import annotations

from rescue.maps.legacy_editor import EDGES, editor_definition
from rescue.rules.adapters.binds import MAZE_ITEMS
from rescue.rules.adapters.common import map_count
from rescue.rules.layout.element_types import MAZE_VICTIM_VALUES
from rescue.run_writes import InvalidJudgeLog


def ordered_scoring_tiles(definition):
    """Every tile cell (``isTile``) as ``(key, tile)``, sorted by cell key text."""
    cells = definition.get("cells") or {}
    entries = [
        (key, cell["tile"])
        for key, cell in cells.items()
        if cell.get("isTile") and isinstance(cell.get("tile"), dict)
    ]
    entries.sort(key=lambda entry: entry[0])
    return entries


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def observe(run_map, payload):
    """``(values by bind, judge log)`` of one Maze run. Raises :class:`InvalidJudgeLog`."""
    definition = editor_definition(run_map)
    events_by_key = _as_dict(payload.get("tiles"))
    items: dict[str, list[dict]] = {kind: [] for kind in MAZE_ITEMS}
    blue, victim_rows = [], []

    for key, tile in ordered_scoring_tiles(definition):
        events = events_by_key.get(key)
        if events is None:
            events = {}
        elif not isinstance(events, dict):
            raise InvalidJudgeLog
        for flag in MAZE_ITEMS:
            if tile.get(flag):
                items[flag].append({"done": bool(events.get(f"scored_{flag}"))})
        if tile.get("blue"):
            blue.append({"visits": map_count(events.get("blue_visits"))})
        linear = definition["cells"][key].get("isLinear")
        victims = tile.get("victims") or {}
        scored = _as_dict(events.get("scored_victims"))
        kits = _as_dict(events.get("rescue_kits"))
        for edge in EDGES:
            marker = victims.get(edge, "None")
            if marker == "None":
                continue
            victim_rows.append(
                {
                    "type": MAZE_VICTIM_VALUES.get(marker, {}).get("type", "other"),
                    "state": tile["victimInfo"][edge]["state"],
                    "scored": bool(scored.get(edge)),
                    "tile": "linear" if linear else "floating",
                    "kits": map_count(kits.get(edge)),
                }
            )
    lops = map_count(payload.get("LoPs"))
    misidentification = map_count(payload.get("misidentification"))
    exit_bonus = bool(payload.get("exitBonus"))
    values = {
        **{f"maze.items.{kind}": rows for kind, rows in items.items()},
        "maze.blue": blue,
        "maze.victims": victim_rows,
        "maze.lops": lops,
        "maze.misidentifications": misidentification,
        "maze.exit": exit_bonus,
    }
    log = {
        "LoPs": lops,
        "tiles": events_by_key,
        "exitBonus": exit_bonus,
        "misidentification": misidentification,
    }
    return values, log
