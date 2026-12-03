"""Rescue Maze: the map and the judge's payload as observations for the engine.

Canonical order: tiles by cell key (as text), victims by edge top, right, bottom, left. The
rescue kit limit of the whole run is applied in this order.
"""

from __future__ import annotations

from rescue.constants import RESCUE_MAZE_VICTIM_EDGES
from rescue.forms import cognitive_ring_status, normalize_maze_map_definition
from rescue.rules.adapters.common import map_count
from rescue.rules.engine import Instance, Observations
from rescue.run_writes import InvalidJudgeLog

_LETTER_VICTIMS = ("PHI", "PSI", "OMEGA")
_LETTER_MAX_KITS = {"PHI": 2, "PSI": 1, "OMEGA": 0}
_COGNITIVE_MAX_KITS = {"harmed": 2, "stable": 1}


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


def _max_kits(victim_type, rings):
    if victim_type == "Cognitive":
        return _COGNITIVE_MAX_KITS.get(cognitive_ring_status(rings or {}), 0)
    return _LETTER_MAX_KITS.get(victim_type, 0)


def observe(run_map, payload, rules):
    """``(observations, judge log)`` of one Maze run. Raises :class:`InvalidJudgeLog`."""
    definition = normalize_maze_map_definition(run_map.definition or {}, instance=run_map)
    events_by_key = _as_dict(payload.get("tiles"))
    instances: dict[str, list[Instance]] = {}

    def add(kind, key, achieved, attrs=None, child_value=0):
        instances.setdefault(f"map_items:{kind}", []).append(
            Instance(key, achieved, attrs or {}, child_value)
        )

    for key, tile in ordered_scoring_tiles(definition):
        events = events_by_key.get(key)
        if events is None:
            events = {}
        elif not isinstance(events, dict):
            raise InvalidJudgeLog
        for flag in ("checkpoint", "speedbump", "ramp", "steps"):
            if tile.get(flag):
                add(flag, key, bool(events.get(f"scored_{flag}")))
        if tile.get("blue"):
            add("blue", key, map_count(events.get("blue_visits")))
        victims = tile.get("victims") or {}
        targets = tile.get("cognitiveTargets") or {}
        scored = _as_dict(events.get("scored_victims"))
        kits = _as_dict(events.get("rescue_kits"))
        for edge in RESCUE_MAZE_VICTIM_EDGES:
            victim_type = victims.get(edge, "None")
            if victim_type == "None":
                continue
            rings = (targets.get(edge) or {}).get("rings")
            add(
                "victim",
                f"{key}:{edge}",
                bool(scored.get(edge)),
                {
                    "victim_class": "letter" if victim_type in _LETTER_VICTIMS else "other",
                    "tile_class": "linear" if events.get("is_linear") else "floating",
                    "kits_allowed": _max_kits(victim_type, rings),
                },
                map_count(kits.get(edge)),
            )
    lops = map_count(payload.get("LoPs"))
    misidentification = map_count(payload.get("misidentification"))
    exit_bonus = bool(payload.get("exitBonus"))
    obs = Observations(
        instances=instances,
        counters={"lop": lops, "misidentification": misidentification},
        inputs={"exit": exit_bonus},
    )
    log = {
        "LoPs": lops,
        "tiles": events_by_key,
        "exitBonus": exit_bonus,
        "misidentification": misidentification,
    }
    return obs, log
