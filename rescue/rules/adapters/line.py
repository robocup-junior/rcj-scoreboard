"""Rescue Line: the map and the judge's payload as values for the graph's binds.

Port of the source CMS's ``initRunData.js`` ``initLine``: every path position of the map lists its
scorable items, the judge marks what the robot achieved, and the checkpoints cut the path into
sections. The payload checks that the Line judge view used to do live here, with the same errors.
"""

from __future__ import annotations

from collections import Counter

from rescue.maps import model as map_model
from rescue.rules.adapters.binds import LINE_ITEMS
from rescue.run_writes import InvalidJudgeLog

#: The items of a path position in the order the old judge screen lists them.
SCORABLE = ("obstacle", "speedbump", "gap", "intersection", "seesaw", "ramp", "checkpoint")
#: Items worth one tick each when a tile holds several; a gap or speed bump counts once per type.
WEIGHTED_ITEMS = ("intersection", "ramp", "obstacle", "seesaw")


def build_line_path_tiles(doc, *, entry_rules=False):
    """One entry per passage of the map's route, ``{"index", "key", "items": [{"item", "count"}]}``.

    The route (:mod:`rescue.maps.line_route`) lists every passage, repeats included, so section
    lengths advance as the rules say; a passage lists only what it newly scores (a hazard scores once
    per intended direction through the course, a checkpoint is reached once). An item is what a type or
    a tile link feeds (its input), never the type's id; ``count`` is how many rows it scores, over all
    the types of the tile that feed it. With ``entry_rules`` (a ramp element counted per run of ramp
    tiles), consecutive ramp positions collapse into one ramp.
    """
    path = []
    for step in map_model.line_path(doc, entry=entry_rules):
        counts = Counter()
        for item in step["items"]:
            name = item["item"]
            counts[name] += item["count"] if name in WEIGHTED_ITEMS else 1
        path.append(
            {
                "index": step["index"],
                "key": step["key"],
                "items": [
                    {"item": name, "count": counts[name]} for name in SCORABLE if name in counts
                ],
            }
        )
    return path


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


def observe(run_map, payload, *, entry=False):
    """``(values by bind, cleaned judge log)`` of one Line run; ``entry``: Line Entry, one ramp per
    run of ramp tiles. Raises :class:`InvalidJudgeLog`."""
    doc = map_model.load(run_map)
    path = build_line_path_tiles(doc, entry_rules=entry)
    scored = _clean_scored_tiles(payload.get("tiles"), path)
    evac_index = map_model.evacuation_lop_index(doc)
    lops = _clean_lops(payload.get("LoPs"), max(checkpoint_count(path) + 1, evac_index + 1))
    live, dead = (map_model.victim_counts(doc)[k] for k in ("live", "dead"))
    order = _clean_rescue_order(payload.get("rescueOrder"), max_live=live, max_dead=dead)
    exit_bonus, showed_up = bool(payload.get("exitBonus")), bool(payload.get("showedUp"))

    items: dict[str, list[dict]] = {kind: [] for kind in LINE_ITEMS}
    stretches = []
    last_checkpoint = 0
    for pos, entry in enumerate(path):
        done = scored.get(str(entry["index"]), ())
        for item in entry["items"]:
            name = item["item"]
            if name == "checkpoint":
                stretches.append(
                    {
                        "tiles": pos - last_checkpoint,
                        "reached": name in done,
                        "lop": lops[len(stretches)],
                    }
                )
                last_checkpoint = pos
            else:
                # A tile with several of an item counts each one on the judge's one mark.
                items[name].extend({"done": name in done} for _ in range(item["count"]))
    # The stretch after the last checkpoint; it only earns with the exit bonus.
    last_stretch = [{"tiles": len(path) - last_checkpoint - 1, "lop": lops[len(stretches)]}]
    values = {
        **{f"line.items.{kind}": rows for kind, rows in items.items()},
        "line.stretches": stretches,
        "line.last_stretch": last_stretch,
        "line.lops_evac": lops[evac_index] if map_model.has_zone(doc) else 0,
        "line.lops_total": sum(lops),
        "line.live_victims": live,
        "line.victims": [
            {"kind": e["victimType"].lower(), "zone": e["zoneType"].lower()} for e in order
        ],
        "line.exit": exit_bonus,
        "line.showed_up": showed_up,
    }
    log = {
        "LoPs": lops,
        "tiles": scored,
        "rescueOrder": order,
        "exitBonus": exit_bonus,
        "showedUp": showed_up,
    }
    return values, log
