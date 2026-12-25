"""Rescue Maze: the map and the judge's payload as values for the graph's binds.

Canonical order: tiles by cell key (as text), victims by edge top, right, bottom, left. The
rescue kit limit of the whole run is applied in this order. A victim is on a linear or a floating
tile as the map's walls say (``rescue.maps.maze_linear``), never as the judge marks.
"""

from __future__ import annotations

from rescue.maps.legacy_editor import EDGES, editor_definition
from rescue.rules.adapters.binds import MAZE_ITEMS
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


def map_count(value) -> int:
    """Any value as a count of at least 0; junk is 0."""
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0


def _as_dict(value):
    return value if isinstance(value, dict) else {}


#: The most visits or kits one tile or victim can hold in a log; the stock screen never gets near it.
MAX_COUNT = 1_000


def _flag(value, strict) -> bool:
    if strict and not isinstance(value, bool):
        raise InvalidJudgeLog
    return bool(value)


def _count(value, strict) -> int:
    if strict:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_COUNT:
            raise InvalidJudgeLog
        return value
    return min(map_count(value), MAX_COUNT)


def _per_edge(value, clean, strict) -> dict:
    if not isinstance(value, dict):
        if strict:
            raise InvalidJudgeLog
        return {}
    if strict and any(edge not in EDGES for edge in value):
        raise InvalidJudgeLog
    return {edge: clean(item, strict) for edge, item in value.items() if edge in EDGES}


def clean_tile_events(events, *, strict=True) -> dict:
    """One tile's events: the scored terrain flags, ``blue_visits``, ``scored_victims`` (an edge's flag)
    and ``rescue_kits`` (an edge's count). Only those are kept, so a log never holds anything but
    numbers and flags. ``strict`` (a judge's post): a value that is no flag or no whole number from 0
    to :data:`MAX_COUNT`, or any other key, is :class:`InvalidJudgeLog`. Not strict (a log stored
    before, scored again): other keys are dropped and counts read as ever (junk is 0)."""
    if not isinstance(events, dict):
        raise InvalidJudgeLog
    flags = {f"scored_{flag}" for flag in MAZE_ITEMS}
    cleaned = {}
    for key, value in events.items():
        if key in flags:
            cleaned[key] = _flag(value, strict)
        elif key == "blue_visits":
            cleaned[key] = _count(value, strict)
        elif key == "scored_victims":
            cleaned[key] = _per_edge(value, _flag, strict)
        elif key == "rescue_kits":
            cleaned[key] = _per_edge(value, _count, strict)
        elif strict:
            raise InvalidJudgeLog
    return cleaned


def observe(run_map, payload, *, strict=True):
    """``(values by bind, judge log)`` of one Maze run. Raises :class:`InvalidJudgeLog`. ``strict`` is for
    what a judge posts; a log stored before and scored again is read leniently (see
    :func:`clean_tile_events`)."""
    definition = editor_definition(run_map)
    raw_tiles = payload.get("tiles")
    if raw_tiles is not None and not isinstance(raw_tiles, dict):
        raise InvalidJudgeLog
    tile_keys = {key for key, _tile in ordered_scoring_tiles(definition)}
    if strict and any(key not in tile_keys for key in raw_tiles or {}):
        raise InvalidJudgeLog
    events_by_key = {
        key: clean_tile_events(events, strict=strict)
        for key, events in (raw_tiles or {}).items()
        if key in tile_keys
    }
    items: dict[str, list[dict]] = {kind: [] for kind in MAZE_ITEMS}
    blue, victim_rows = [], []

    for key, tile in ordered_scoring_tiles(definition):
        events = events_by_key.get(key, {})
        for flag in MAZE_ITEMS:
            done = bool(events.get(f"scored_{flag}"))
            items[flag].extend({"done": done} for _ in range(tile[flag]))
        visits = map_count(events.get("blue_visits"))
        blue.extend({"visits": visits} for _ in range(tile["blue"]))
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
                    "type": tile["victimInfo"][edge]["type"],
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
