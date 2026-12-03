"""Pure Python ports of the source CMS's per-event scoring formulas.

Source of truth: ``rcj-rescue-cms-1/helper/scoreCalculatorRules/2026.js``.
The source CMS records raw judging events client-side (which tiles had
which scored items, an ordered victim-rescue log, LoP counts, etc.) and
recomputes the authoritative score server-side from that event log on
every judge action (``calculateLineScore`` / ``calculateMazeScore``,
pure functions of a populated ``run`` object -- no DB access, no
side effects). This module ports those functions to plain Python
functions of primitives/dicts so they are trivially unit-testable and
reusable outside of any Django view (e.g. offline re-scoring from a
stored ``RescueRun.judge_log``).

Each league (Line, Maze, Simulation) owns a top-level ``calculate_*``
function in this shared file -- see ``rescue/judging_line.py`` /
``rescue/judging_maze.py`` for the Django views that call these.
"""

from __future__ import annotations

import math

from rescue.constants import RESCUE_MAZE_VICTIM_EDGES
from rescue.forms import cognitive_ring_status


def calculate_line_score(
    lops: list[int],
    tiles: list[dict],
    rescue_order: list[dict],
    evacuation_area_lop_index: int,
    live_victim_count: int,
    exit_bonus: bool,
    showed_up: bool,
) -> dict:
    """Faithful port of ``calculateLineScore`` (2026.js:8-95).

    Args:
        lops: One LoP (Lack-of-Progress) count per checkpoint segment,
            in order -- ``lops[i]`` is the LoP count charged against the
            ``i``-th checkpoint (0-indexed) and, after the last real
            checkpoint, the segment running to the finish/exit
            (indexed by the final ``checkpoint_count``, i.e. ``lops``
            must have ``len(tiles-derived checkpoint count) + 1``
            entries whenever ``exit_bonus`` is set). Source:
            ``run.LoPs`` (2026.js:18-20, 29, 65, 76).
        tiles: Ordered tile list (index ``i`` = the tile's position
            along the run path, matching ``run.tiles`` / the map's
            tile order). Each tile is
            ``{"scoredItems": [{"item": <kind>, "scored": 0|1, "count"?: int}, ...]}``
            with ``item`` in ``checkpoint|gap|intersection|obstacle|
            speedbump|ramp|seesaw`` (2026.js:22-54).
        rescue_order: Ordered victim-evacuation log, each entry
            ``{"victimType": "LIVE"|"DEAD", "zoneType": "RED"|"GREEN"}``
            (2026.js:58-71).
        evacuation_area_lop_index: Index into ``lops`` used for the
            victim-evacuation multiplier (source: ``run.map.
            EvacuationAreaLoPIndex``, 2026.js:65).
        live_victim_count: Total live victims on the map (source:
            ``run.map.victims.live``, 2026.js:63) -- a DEAD victim only
            counts toward the multiplier once this many LIVE victims
            have already been rescued.
        exit_bonus: Whether the team declared/earned the exit bonus
            (source: ``run.exitBonus``, 2026.js:73-77).
        showed_up: Whether the team showed up to the run at all
            (source: ``run.showedUp``, 2026.js:81-83) -- note the score
            also gets the same +5 implicitly whenever ``score > 0``
            even if this is ``False``.

    Returns:
        ``{"raw_score": int, "score": int, "multiplier": float}``
        matching the source's ``{raw_score, score, multiplier}``
        (2026.js:87-90). ``score`` is ``Math.round(raw_score * multiplier)``,
        i.e. halves round up (``floor(x + 0.5)``), not Python's half-to-even.
    """
    score = 0
    multiplier = 1.0

    last_checkpoint_tile = 0
    checkpoint_count = 0

    total_lops = sum(lops)

    for i, tile in enumerate(tiles):
        for scored_item in tile.get("scoredItems", []):
            item = scored_item.get("item")
            scored = scored_item.get("scored", 0)
            count = scored_item.get("count", 1)
            if item == "checkpoint":
                tile_count = i - last_checkpoint_tile
                score += max(tile_count * (5 - 2 * lops[checkpoint_count]), 0) * scored
                last_checkpoint_tile = i
                checkpoint_count += 1
            elif item in ("gap", "speedbump"):
                score += 10 * scored
            elif item in ("intersection", "ramp"):
                score += 10 * scored * count
            elif item in ("obstacle", "seesaw"):
                score += 20 * scored * count

    error = 1
    if rescue_order:
        live_count = 0
        for victim in rescue_order:
            victim_type = victim.get("victimType")
            zone_type = victim.get("zoneType")
            if victim_type == "LIVE" and zone_type == "RED":
                continue
            if victim_type == "DEAD" and zone_type == "GREEN":
                continue
            if victim_type == "DEAD" and live_count != live_victim_count:
                continue

            multiplier *= max(1400 - 50 * lops[evacuation_area_lop_index], 1250)
            error *= 1000
            if victim_type == "LIVE":
                live_count += 1
        multiplier /= error

    if exit_bonus:
        score += max(60 - 5 * total_lops, 0)
        tile_count = len(tiles) - last_checkpoint_tile - 1
        score += max(tile_count * (5 - 2 * lops[checkpoint_count]), 0)

    # 5 points for placing the robot on the first drop tile (start).
    # Implicitly counts as "showed up" if anything else scored.
    if showed_up or score > 0:
        score += 5

    # JavaScript Math.round (2026.js:85): halves round up, so 40.5 -> 41.
    final_score = math.floor(score * multiplier + 0.5)

    return {"raw_score": score, "score": final_score, "multiplier": multiplier}


#: Source: ``models/simRun.js:26-27`` (minutes <= 10) and the judge
#: stopwatch's auto-stop at 600 000 ms (``simulation_2026.js:129-144``).
SIMULATION_MAX_TIME_SECONDS = 600


def calculate_simulation_score(
    score: int,
    minutes: int,
    seconds: int,
) -> dict:
    """Port of Rescue Simulation's scoring path.

    Unlike Line/Maze, the source CMS has **no** event-driven formula for
    Simulation: ``simulation_2026.js`` (public/javascripts/judge/) never
    builds a tile/scoredItems log, and its server-side PUT handler
    (``routes/api/simRuns.js:261-381``) never calls
    ``calculateLineScore``/``calculateMazeScore`` (or any calculator at
    all) -- ``copyProperties`` (simRuns.js:307-331) just copies whatever
    numeric ``score``/``time`` the judge typed
    (``judge/simulation_2026.pug:109,124-129``) straight onto the run.
    Verified by reading both files in full; this is a deliberate finding,
    not an assumption -- see ``rescue/judging_simulation.py`` module
    docstring for the fuller writeup.

    This function is therefore not a "scoring formula" port so much as a
    faithful port of the two numeric rules the source *does* enforce
    around that raw entry, so the same value can't silently drift between
    the judge UI's live preview and the authoritative server write:

    - The DB-level score floor: ``models/simRun.js:24``,
      ``score: {type: Number, min: -1000}``.
    - The clock cap: ``models/simRun.js:26-27`` caps ``time.minutes`` at
      10 / ``time.seconds`` at 59, and the client
      (``simulation_2026.js:129-144``) auto-stops the running stopwatch
      the instant elapsed time reaches ``600*1000`` ms (10:00), i.e. a
      hardcoded 600s cap.

    Simulation has no maps (``rescue.models.MAP_STAGE_TYPES`` is Line/Maze
    only), so the cap is the source's fixed 600s
    (:data:`SIMULATION_MAX_TIME_SECONDS`), always applied.

    Args:
        score: Judge-entered raw point total.
        minutes: Judge-entered/timer-derived elapsed minutes.
        seconds: Judge-entered/timer-derived elapsed seconds.

    Returns:
        ``{"raw_score": int, "score": int, "time_seconds": int}``.
        ``raw_score`` always equals ``score`` -- Simulation has no
        distinct pre-adjustment "raw" value in the source, unlike Line/
        Maze's ``multiplier``. ``RescueRun.adjustment`` (a separate,
        host-applied override) is untouched by this function, same as
        Line/Maze.
    """
    clamped_score = max(int(score), -1000)
    total_seconds = min(max(int(minutes) * 60 + int(seconds), 0), SIMULATION_MAX_TIME_SECONDS)
    return {"raw_score": clamped_score, "score": clamped_score, "time_seconds": total_seconds}


# ---------------------------------------------------------------------------
# Rescue Maze
# ---------------------------------------------------------------------------

MAZE_MAX_BLUE_BONUS = 40
MAZE_BLUE_VISIT_PENALTY = 10
MAZE_MAX_RESCUE_KITS = 8

_MAZE_LETTER_VICTIM_TYPES = ("PHI", "PSI", "OMEGA")
_MAZE_LETTER_VICTIM_MAX_KITS = {"PHI": 2, "PSI": 1, "OMEGA": 0}
# Cognitive max-kits by ring-computed status (source: 2026.js:159-173
# getVictimMaxKits's Cognitive branch -- total===2 "Harmed"=2 kits,
# total===1 "Stable"=1 kit, else (Unharmed/Dummy)=0 kits, matched here via
# rescue.forms.cognitive_ring_status's identical ring-sum computation).
_MAZE_COGNITIVE_MAX_KITS = {"harmed": 2, "stable": 1}


def is_maze_victim_letter_type(victim_type: str) -> bool:
    """True for the three 2026 letter-victim types (PHI/PSI/OMEGA), as
    opposed to a "Cognitive" 5-ring target. Source: 2026.js:296-304
    ``isVictimOfTypeLetter``. Legacy pre-2026 victim values (H/S/U/Red/
    Yellow/Green) are NOT letter types per the source -- they fall through
    to the (lower-value) non-letter scoring branch, same as here."""
    return victim_type in _MAZE_LETTER_VICTIM_TYPES


def _maze_victim_max_kits(victim_type: str, cognitive_rings: dict | None) -> int:
    """Source: 2026.js:159-173 ``getVictimMaxKits``.

    The source's ``leagueType === 'entry'`` branch (flat max of 1 kit,
    regardless of victim type) is intentionally not ported: this
    scoreboard's ``normalize_maze_map_definition`` (rescue/forms.py)
    already clears every victim placement down to "None" for Entry-league
    maps, so no Entry-league tile can ever reach this function with a
    scoreable victim in the first place -- the branch is dead code here.
    """
    if victim_type == "Cognitive":
        status = cognitive_ring_status(cognitive_rings or {})
        return _MAZE_COGNITIVE_MAX_KITS.get(status, 0)
    return _MAZE_LETTER_VICTIM_MAX_KITS.get(victim_type, 0)


def _maze_add_victim_count(victims: dict, victim_type: str, kits: int = 0) -> None:
    """Source: 2026.js:306-310 ``addVictimCount``."""
    entry = victims.setdefault(victim_type, {"count": 0, "kits": 0})
    entry["count"] += 1
    entry["kits"] += kits


def calculate_maze_score(
    lops: int,
    tiles: list[dict],
    exit_bonus: bool,
    misidentification: int,
) -> dict:
    """Faithful port of ``calculateMazeScore`` (2026.js:102-294).

    Unlike the source, which re-derives each tile's static map attributes
    by matching ``run.tiles[i]``'s coordinate against ``run.map.cells`` on
    every call, each element of ``tiles`` here is already a *merged*
    static-map-attributes + judge-recorded-events record for one scorable
    tile -- see ``rescue.judging_maze`` for how the view builds this list
    from ``RescueMap.definition`` plus ``RescueRun.judge_log``. No
    coordinate lookup is needed inside this pure function.

    ``lops`` mirrors the source's ``run.LoPs`` read as a single NUMBER at
    2026.js:278 -- Maze tracks one running Lack-of-Progress count for the
    whole run, unlike Line's per-checkpoint-segment ``LoPs`` array.

    Each ``tiles[]`` element is a dict:
      ``is_linear`` (bool): judge-set per source ``mapTiles[coord].isLinear``
        (source: the map editor's wall-connectivity flood fill --
        ``rcj-rescue-cms-1/public/javascripts/admin/mapEditor/maze_2026.js``
        lines 405-522 -- marking tiles adjacent to a connected corridor of
        *placed walls* as "linear" (worth fewer points) vs. open/branching
        "floating" tiles (worth more). This scoreboard's maze map editor
        (``rescue/forms.py`` ``normalize_maze_map_definition``) does not
        capture/persist that topology, so it cannot be derived after the
        fact here; instead the judge UI exposes it as a per-tile toggle
        the judge sets by eye (a maze corridor's linear-vs-floating shape
        is immediately visually obvious standing at the physical field,
        unlike anything else in this event log) -- documented design
        choice, not a missing feature.
      ``checkpoint``/``speedbump``/``ramp``/``steps``/``blue`` (bool): map-
        static tile flags (source: ``mapTiles[coord].tile.<flag>``).
      ``scored_checkpoint``/``scored_speedbump``/``scored_ramp``/
        ``scored_steps`` (bool): judge event -- source
        ``tile.scoredItems.<flag>``.
      ``blue_visits`` (int): judge event count -- source
        ``tile.scoredItems.blue``.
      ``victims`` (dict[str, str]): static per-edge victim type keyed by
        ``rescue.constants.RESCUE_MAZE_VICTIM_EDGES`` ("top"/"right"/
        "bottom"/"left"), value one of
        ``rescue.constants.RESCUE_MAZE_VICTIM_TYPES`` -- source
        ``mapTiles[coord].tile.victims``.
      ``cognitive_rings`` (dict[str, dict | None]): per-edge ring colors
        (``rescue.constants.RESCUE_MAZE_COGNITIVE_RING_KEYS`` ->
        ``rescue.constants.RESCUE_MAZE_COGNITIVE_RING_COLORS``), only
        meaningful where ``victims[edge] == "Cognitive"`` -- source
        ``mapTiles[coord].tile.cognitiveTargets``.
      ``scored_victims`` (dict[str, bool]): judge event, per edge -- source
        ``tile.scoredItems.victims``.
      ``rescue_kits`` (dict[str, int]): judge event, kits dropped per edge
        -- source ``tile.scoredItems.rescueKits``.

    Returns ``{"score": int, "victims": [{"type", "count", "kits"}, ...],
    "kits": int}``, matching the source's return shape exactly.
    """
    score = 0
    victims: dict[str, dict[str, int]] = {}
    rescue_kits_total = 0
    blue_tiles_visited = 0
    stairs_navigation = 0
    ramp_navigation = 0
    kits_by_victim: dict[str, int] = {}

    for tile_index, tile in enumerate(tiles):
        is_linear = bool(tile.get("is_linear"))

        if tile.get("scored_speedbump") and tile.get("speedbump"):
            score += 5
        if tile.get("scored_checkpoint") and tile.get("checkpoint"):
            score += 10
        if tile.get("scored_ramp") and tile.get("ramp"):
            ramp_navigation += 1
            score += 10
        if tile.get("scored_steps") and tile.get("steps"):
            stairs_navigation += 1
            score += 10

        if tile.get("blue"):
            blue_visits = tile.get("blue_visits") or 0
            if blue_visits > 0:
                score += max(0, MAZE_MAX_BLUE_BONUS - blue_visits * MAZE_BLUE_VISIT_PENALTY)
                if blue_visits == 1:
                    blue_tiles_visited += 1

        victim_types = tile.get("victims") or {}
        scored_victims = tile.get("scored_victims") or {}
        rescue_kits_dropped = tile.get("rescue_kits") or {}
        cognitive_rings = tile.get("cognitive_rings") or {}

        for edge in RESCUE_MAZE_VICTIM_EDGES:
            victim_type = victim_types.get(edge, "None")
            if victim_type == "None" or not scored_victims.get(edge):
                continue

            kits_added = 0
            if rescue_kits_total < MAZE_MAX_RESCUE_KITS:
                max_kits = _maze_victim_max_kits(victim_type, cognitive_rings.get(edge))
                dropped = rescue_kits_dropped.get(edge, 0) or 0
                valid = min(dropped, max_kits, MAZE_MAX_RESCUE_KITS - rescue_kits_total)
                if valid > 0:
                    victim_key = f"{tile_index}:{edge}"
                    kits_by_victim[victim_key] = kits_by_victim.get(victim_key, 0) + valid
                    rescue_kits_total += valid
                    kits_added = valid

            type_key = victim_type
            if victim_type == "Cognitive":
                type_key = f"Cognitive:{cognitive_ring_status(cognitive_rings.get(edge) or {})}"
            _maze_add_victim_count(victims, type_key, kits_added)

            if is_maze_victim_letter_type(victim_type):
                score += 5 if is_linear else 15
            else:
                score += 10 if is_linear else 30

    total_victim_count = sum(v["count"] for v in victims.values())

    # - 1 successful kit to the same victim => 10 points
    # - 2 successful kits to the same victim => 30 points (source:
    #   2026.js:267-274 -- a step function, not linear per-kit scoring).
    kit_score = 0
    for kits in kits_by_victim.values():
        capped = min(kits, 2)
        if capped == 1:
            kit_score += 10
        elif capped == 2:
            kit_score += 30
    score += kit_score

    # Reliability bonus: (SVI)x10 + (SRD)x10 + (SBV)x10 - (LoP)x15, floored
    # at 0 (source: 2026.js:277-279).
    reliability_bonus = (
        total_victim_count * 10
        + min(rescue_kits_total, MAZE_MAX_RESCUE_KITS) * 10
        + blue_tiles_visited * 10
        - lops * 15
    )
    score += max(reliability_bonus, 0)

    # Exit bonus: (SVI)x10 + (SBV)x10 + (SSN)x5 + (SRN)x5 (source:
    # 2026.js:281-285).
    if exit_bonus:
        score += (
            total_victim_count * 10
            + blue_tiles_visited * 10
            + stairs_navigation * 5
            + ramp_navigation * 5
        )

    # Misidentification penalty never drives the score negative on its own
    # (source: 2026.js:287 ``score -= Math.min(run.misidentification * 5,
    # score)``).
    score -= min(misidentification * 5, score)

    return {
        "score": score,
        "victims": [
            {"type": t, "count": v["count"], "kits": v["kits"]} for t, v in victims.items()
        ],
        "kits": min(rescue_kits_total, MAZE_MAX_RESCUE_KITS),
    }


# ---------------------------------------------------------------------------
# Frozen copy of the old judge-view logic (payload cleaning + scorer calls), the oracle of the
# differential test in rescue/tests/test_rules_parity.py. Do not edit; it is today's behaviour.
# ---------------------------------------------------------------------------

from rescue.forms import normalize_line_map_definition, normalize_maze_map_definition  # noqa: E402
from rescue.run_writes import InvalidJudgeLog  # noqa: E402


def _map_count(value):
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0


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
        ("obstacle", _map_count(tile_items.get("obstacles"))),
        ("speedbump", _map_count(tile_items.get("speedbumps"))),
        ("gap", _map_count(tile_type.get("gaps"))),
        ("intersection", _map_count(tile_type.get("intersections"))),
        ("seesaw", _map_count(tile_type.get("seesaw"))),
        ("ramp", 1 if tile_items.get("rampPoints") else 0),
        ("checkpoint", 1 if tile.get("checkPoint") else 0),
    )
    return [{"item": item, "count": count} for item, count in counts if count > 0]


def build_line_path_tiles(definition, *, entry_rules=False):
    """One entry per path index, every scorable map item listed.

    Port of ``rcj-rescue-cms-1/helper/initRunData.js`` ``initLine``: a
    tile the path crosses several times (``tile["index"]`` holds every
    visit, see ``static/js/rescue_map_editor.js``'s ``updateTileIndex``)
    gets one run position per visit, and every map item -- including
    checkpoints the robot never reaches -- is listed so checkpoint
    distances and the LoP segment index advance exactly as in the source.
    The path length is derived from the highest tile index (the editor's
    ``indexCount`` is the same value on a consistent map). With
    ``entry_rules`` (source rules ``2025E``/``2026E``, i.e. Line Entry),
    consecutive ramp positions collapse into one scorable ramp.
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


def _clean_scored_tiles(raw, path):
    """Validate the browser's ``{path index: [scored item names]}`` map.

    Raises :class:`InvalidJudgeLog` for anything the stock UI never
    sends: a non-object, an unknown path index, a non-list value, or an
    item name not present at that path position.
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


def _scoring_tiles(path, scored_by_index):
    return [
        {
            "scoredItems": [
                {
                    "item": item["item"],
                    "scored": int(item["item"] in scored_by_index.get(str(entry["index"]), ())),
                    "count": item["count"],
                }
                for item in entry["items"]
            ]
        }
        for entry in path
    ]


def _checkpoint_count(path):
    return sum(1 for entry in path for item in entry["items"] if item["item"] == "checkpoint")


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
    """Valid evacuation entries, capped per victim type at the map's
    live/dead counts (source UI cap: ``line_2026.js`` ``addVictim``)."""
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


def _ordered_scoring_tiles(definition):
    """Every tile cell (``isTile: True``), sorted by cell key for a stable,
    deterministic iteration order.

    Unlike Line, Maze's ``calculate_maze_score`` has no path-distance-
    dependent scoring (no checkpoint-segment tile-count term) -- tile
    order only needs to be *stable* (it feeds ``kits_by_victim``'s
    ``f"{tile_index}:{edge}"`` identity key), not a physically walked
    path. Sorting by cell key is simpler and sufficient.
    """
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


def _build_tiles_payload(ordered_cells, judge_events_by_key):
    """Merge each tile's static map attributes with the judge's recorded
    events for that tile into the dict shape ``calculate_maze_score``
    expects (see its docstring).

    Raises :class:`InvalidJudgeLog` when a tile's events are not an object.
    """
    tiles = []
    for tile_key, tile in ordered_cells:
        events = judge_events_by_key.get(tile_key)
        if events is None:
            events = {}
        elif not isinstance(events, dict):
            raise InvalidJudgeLog
        victims = tile.get("victims") or {}
        cognitive_targets = tile.get("cognitiveTargets") or {}
        cognitive_rings = {
            edge: (cognitive_targets.get(edge) or {}).get("rings")
            for edge in RESCUE_MAZE_VICTIM_EDGES
        }
        scored_victims = _as_dict(events.get("scored_victims"))
        rescue_kits = _as_dict(events.get("rescue_kits"))
        tiles.append(
            {
                "is_linear": bool(events.get("is_linear")),
                "checkpoint": bool(tile.get("checkpoint")),
                "speedbump": bool(tile.get("speedbump")),
                "ramp": bool(tile.get("ramp")),
                "steps": bool(tile.get("steps")),
                "blue": bool(tile.get("blue")),
                "scored_checkpoint": bool(events.get("scored_checkpoint")),
                "scored_speedbump": bool(events.get("scored_speedbump")),
                "scored_ramp": bool(events.get("scored_ramp")),
                "scored_steps": bool(events.get("scored_steps")),
                "blue_visits": _map_count(events.get("blue_visits")),
                "victims": victims,
                "cognitive_rings": cognitive_rings,
                "scored_victims": {
                    edge: bool(scored_victims.get(edge)) for edge in RESCUE_MAZE_VICTIM_EDGES
                },
                "rescue_kits": {
                    edge: _map_count(rescue_kits.get(edge)) for edge in RESCUE_MAZE_VICTIM_EDGES
                },
            }
        )
    return tiles


def legacy_line(run_map, payload, *, entry):
    """(score, raw_score) the old Line judge view stored."""
    definition = normalize_line_map_definition(run_map.definition or {}, instance=run_map)
    path = build_line_path_tiles(definition, entry_rules=entry)
    scored_by_index = _clean_scored_tiles(payload.get("tiles"), path)
    evac_index = int(definition.get("EvacuationAreaLoPIndex") or 0)
    lops = _clean_lops(payload.get("LoPs"), max(_checkpoint_count(path) + 1, evac_index + 1))
    victims = definition.get("victims") or {}
    live = int(victims.get("live") or 0)
    order = _clean_rescue_order(
        payload.get("rescueOrder"), max_live=live, max_dead=int(victims.get("dead") or 0)
    )
    result = calculate_line_score(
        lops=lops,
        tiles=_scoring_tiles(path, scored_by_index),
        rescue_order=order,
        evacuation_area_lop_index=evac_index,
        live_victim_count=live,
        exit_bonus=bool(payload.get("exitBonus")),
        showed_up=bool(payload.get("showedUp")),
    )
    return result["score"], result["raw_score"]


def legacy_maze(run_map, payload):
    """(score, raw_score) the old Maze judge view stored."""
    definition = normalize_maze_map_definition(run_map.definition or {}, instance=run_map)
    tiles = _build_tiles_payload(_ordered_scoring_tiles(definition), _as_dict(payload.get("tiles")))
    result = calculate_maze_score(
        lops=_map_count(payload.get("LoPs")),
        tiles=tiles,
        exit_bonus=bool(payload.get("exitBonus")),
        misidentification=_map_count(payload.get("misidentification")),
    )
    return result["score"], result["score"]
