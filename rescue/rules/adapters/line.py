"""Rescue Line: the map and the judge's payload as observations for the engine.

Port of the source CMS's ``initRunData.js`` ``initLine``: every path position of the map lists its
scorable items, the judge marks what the robot achieved, and the checkpoints cut the path into
sections. The payload checks that the Line judge view used to do live here, with the same errors.
"""

from __future__ import annotations

from rescue.forms import normalize_line_map_definition
from rescue.rules.adapters.common import map_count
from rescue.rules.engine import Instance, Observations
from rescue.run_writes import InvalidJudgeLog


def _tile_path_indices(tile):
    return [
        index
        for index in (tile.get("index") or [])
        if isinstance(index, int) and not isinstance(index, bool) and index >= 0
    ]


def _tile_scorable_items(tile):
    """Scorable items of one map tile, in ``initRunData.js``'s push order
    (obstacle, speedbump, gap, intersection, seesaw, ramp, checkpoint)."""
    tile_type = tile.get("tileType") or {}
    tile_items = tile.get("items") or {}
    counts = (
        ("obstacle", map_count(tile_items.get("obstacles"))),
        ("speedbump", map_count(tile_items.get("speedbumps"))),
        ("gap", map_count(tile_type.get("gaps"))),
        ("intersection", map_count(tile_type.get("intersections"))),
        ("seesaw", map_count(tile_type.get("seesaw"))),
        ("ramp", 1 if tile_items.get("rampPoints") else 0),
        ("checkpoint", 1 if tile.get("checkPoint") else 0),
    )
    return [{"item": item, "count": count} for item, count in counts if count > 0]


def build_line_path_tiles(definition, *, entry_rules=False):
    """One entry per path index, every scorable map item listed.

    A tile the path crosses several times (``tile["index"]`` holds every visit) gets one run
    position per visit, and every map item, including checkpoints the robot never reaches, is
    listed so section lengths advance exactly as in the source. With ``entry_rules`` (a ramp
    element counted per run of ramp tiles), consecutive ramp positions collapse into one ramp.
    """
    tiles = definition.get("tiles") or {}
    length = 0
    for tile in tiles.values():
        for index in _tile_path_indices(tile):
            length = max(length, index + 1)
    path = [{"index": i, "key": None, "items": []} for i in range(length)]
    for tile_key, tile in tiles.items():
        items = _tile_scorable_items(tile)
        for index in _tile_path_indices(tile):
            path[index]["key"] = tile_key
            path[index]["items"].extend(dict(item) for item in items)

    if entry_rules:
        ramp_continues = False
        for entry in reversed(path):
            ramp = next((item for item in entry["items"] if item["item"] == "ramp"), None)
            if ramp is None:
                ramp_continues = False
            elif ramp_continues:
                entry["items"].remove(ramp)
            else:
                ramp_continues = True
    return path


def entry_rules(rules: dict) -> bool:
    """Whether the rules count one ramp per run of ramp tiles (Line Entry)."""
    return any(
        e.get("count_unit") == "consecutive_run" and e["source"] == {"map_items": "ramp"}
        for e in rules["elements"]
    )


def checkpoint_count(path):
    return sum(1 for entry in path for item in entry["items"] if item["item"] == "checkpoint")


def _clean_scored_tiles(raw, path):
    """Validate the browser's ``{path index: [scored item names]}`` map.

    Raises :class:`InvalidJudgeLog` for anything the stock UI never sends: a non-object, an
    unknown path index, a non-list value, or an item name not present at that path position.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InvalidJudgeLog
    cleaned = {}
    for raw_index, names in raw.items():
        try:
            index = int(raw_index)
        except TypeError, ValueError:
            raise InvalidJudgeLog from None
        if str(index) != str(raw_index) or not 0 <= index < len(path):
            raise InvalidJudgeLog
        if not isinstance(names, list):
            raise InvalidJudgeLog
        available = {item["item"] for item in path[index]["items"]}
        if any(not isinstance(name, str) or name not in available for name in names):
            raise InvalidJudgeLog
        if names:
            cleaned[str(index)] = sorted(set(names))
    return cleaned


def _clean_lops(raw, length):
    cleaned = []
    for i in range(length):
        try:
            value = int(raw[i])
        except IndexError, KeyError, TypeError, ValueError, OverflowError:
            value = 0
        cleaned.append(max(value, 0))
    return cleaned


def _clean_rescue_order(raw, *, max_live, max_dead):
    """Valid evacuation entries, capped per victim type at the map's live/dead counts."""
    cleaned = []
    if not isinstance(raw, list):
        return cleaned
    remaining = {"LIVE": max_live, "DEAD": max_dead}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        victim_type = entry.get("victimType")
        zone_type = entry.get("zoneType")
        if victim_type not in ("LIVE", "DEAD") or zone_type not in ("RED", "GREEN"):
            continue
        if remaining[victim_type] <= 0:
            continue
        remaining[victim_type] -= 1
        cleaned.append({"victimType": victim_type, "zoneType": zone_type})
    return cleaned


def observe(run_map, payload, rules):
    """``(observations, cleaned judge log)`` of one Line run. Raises :class:`InvalidJudgeLog`."""
    definition = normalize_line_map_definition(run_map.definition or {}, instance=run_map)
    path = build_line_path_tiles(definition, entry_rules=entry_rules(rules))
    scored = _clean_scored_tiles(payload.get("tiles"), path)
    evac_index = int(definition.get("EvacuationAreaLoPIndex") or 0)
    lops = _clean_lops(payload.get("LoPs"), max(checkpoint_count(path) + 1, evac_index + 1))
    victims = definition.get("victims") or {}
    live, dead = int(victims.get("live") or 0), int(victims.get("dead") or 0)
    order = _clean_rescue_order(payload.get("rescueOrder"), max_live=live, max_dead=dead)
    exit_bonus, showed_up = bool(payload.get("exitBonus")), bool(payload.get("showedUp"))

    instances: dict[str, list[Instance]] = {}
    last_checkpoint, sections = 0, 0
    for pos, entry in enumerate(path):
        done = scored.get(str(entry["index"]), ())
        for item in entry["items"]:
            name = item["item"]
            if name == "checkpoint":
                inst = Instance(
                    f"checkpoint:{sections}",
                    name in done,
                    {"tiles": pos - last_checkpoint, "section": sections},
                )
                instances.setdefault("sections:checkpoints", []).append(inst)
                last_checkpoint, sections = pos, sections + 1
            else:
                inst = Instance(f"{pos}:{name}", name in done, {"count": item["count"]})
                instances.setdefault(f"map_items:{name}", []).append(inst)
    # The stretch after the last checkpoint; it only earns with the exit bonus.
    instances["sections:last"] = [
        Instance("last", True, {"tiles": len(path) - last_checkpoint - 1, "section": sections})
    ]
    obs = Observations(
        instances=instances,
        counters={"lop": lops},
        section_index={"evacuation": evac_index},
        inputs={"exit": exit_bonus, "showed_up": showed_up},
        ordered={
            "rescue_order": [
                {
                    "kind": e["victimType"].lower(),
                    "zone": e["zoneType"].lower(),
                    "expected_zone": "green" if e["victimType"] == "LIVE" else "red",
                }
                for e in order
            ]
        },
        map_attrs={"live_victims": live, "dead_victims": dead},
    )
    log = {
        "LoPs": lops,
        "tiles": scored,
        "rescueOrder": order,
        "exitBonus": exit_bonus,
        "showedUp": showed_up,
    }
    return obs, log
