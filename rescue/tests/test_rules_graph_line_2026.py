"""Rescue Line 2026 as built in the rule builder, one test per scoring rule, worked out by hand.

The expected values come from reading the bundled graph (``rcj-rule-sets.json``), not from running
it: each test says which nodes it traces and shows the arithmetic. The graph is read with fixed
assumptions: 2 live victims and 1 dead victim per field (node ``number1`` = 2 live ones), and two inputs
are not bound yet:
``list1`` ("Stretch from last checkpoint") and ``time1`` ("Time").

Trace of the graph, with the ids used in the comments:

* items: ``in_<item>`` (ticks) x ``pp_<item>.each`` (gap, speed bump, intersection, ramp 10 each,
  obstacle, seesaw 20 each) -> ``sum_el.out``
* stretches: ``in_stretches`` rows (tiles, lop): ``t_stretch.points`` = tiles x ``t_stretch.per_tile``
  (lookup [5, 3, 1, 0] by lop, a lop above 3 reads 0) -> ``t_stretch.out`` (sum) -> ``sum_el.out``
* exit: ``c_exit.out`` = (exit ticked ? ``fl_exit.out`` : 0); ``fl_exit.out`` = max(10, ``b_exit.out``);
  ``b_exit.out`` = 60 + (-5) x ``add1`` ; ``add1`` = lops of ``in_stretches`` + lops of ``list1``
* ``sum_raw.out`` = ``sum_el.out`` + ``c_exit.out`` + 5 (``fx_5.out``) = the raw score
* multiplier: ``fa_evac.out`` = ``fa_evac.factor`` ^ ``fa_evac.counted`` with factor =
  max(1.25, 1.4 - 0.05 x lops of ``list1``) and counted = the victims that count: a live one always
  (``in_order`` kind live), a dead one only when exactly 2 live ones came before it
  (``fa_evac.before`` == ``number1``, "enough")
* score = round half up (``rnd.out``) of raw x multiplier
"""

from types import SimpleNamespace

import pytest

from rescue.rules.adapters import line
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.rules.graph.evaluate import evaluate
from rescue.tests.test_rules_graph_parity import BUNDLED, score_with_graph
from rescue.tests.views_helpers import _cms_map_definition

LINE_2026 = BUNDLED["Rescue Line 2026"]
LIVE, DEAD = "LIVE", "DEAD"


def _tile(index, *, cp=False, gaps=0, bumps=0, inter=0, ramp=False, obst=0, seesaw=0, x=None):
    x = index if x is None else x
    return {
        "x": x,
        "y": 0,
        "z": 0,
        "rot": 0,
        "tileType": {
            "_id": f"t{x}",
            "image": f"t{x}.png",
            "gaps": gaps,
            "intersections": inter,
            "seesaw": seesaw,
            "paths": [],
        },
        "items": {"obstacles": obst, "speedbumps": bumps, "rampPoints": ramp},
        "checkPoint": cp,
        "index": [index],
        "next": [],
        "next_dir": [],
    }


def _definition(*tiles):
    return _cms_map_definition(
        tiles={f"{t['x']},0,0": t for t in tiles},
        victims={"live": 2, "dead": 1},
        EvacuationAreaLoPIndex=0,
    )


def _run(map_tiles, /, **payload):
    """``(score, raw)`` of a judged run on a map of ``map_tiles``, through the adapter and the binds."""
    run_map = SimpleNamespace(definition=_definition(*map_tiles))
    score, raw, _time = score_with_graph(line, run_map, payload, LINE_2026)
    return score, raw


def _order(*kinds):
    return [{"victimType": k, "zoneType": "GREEN"} for k in kinds]


# Two checkpoints: a stretch of 1 tile (path index 0 -> 1) and one of 3 tiles (1 -> 4).
TWO_CP = [_tile(0), _tile(1, cp=True), _tile(2), _tile(3), _tile(4, cp=True)]
BOTH_REACHED = {"1": ["checkpoint"], "4": ["checkpoint"]}


def test_showed_up_gives_5_when_ticked_or_when_anything_scored():
    # c_showed.out = If(in_showed_up or "elements + exit bonus above 0", 5, 0), as in Line Entry 2026
    # and the source CMS (``showed_up or score > 0``). An empty run that did not show up scores 0.
    assert _run([]) == (0, 0)
    assert _run([], showedUp=False, exitBonus=False) == (0, 0)
    assert _run([], showedUp=True) == (5, 5)
    # A ticked gap (10) gives the 5 without the tick; ticking it as well adds nothing more.
    gap = [_tile(0, gaps=1)]
    assert _run(gap, tiles={"0": ["gap"]}) == (15, 15)
    assert _run(gap, tiles={"0": ["gap"]}, showedUp=True) == (15, 15)


@pytest.mark.parametrize(
    "tiles, ticked, points",
    [
        # Gap: 10 each; a tile holds at most one gap row. 2 gap tiles: 2 x 10 = 20, one: 10.
        ([_tile(0, gaps=1), _tile(1, gaps=1)], {"0": ["gap"], "1": ["gap"]}, 20),
        ([_tile(0, gaps=1), _tile(1, gaps=1)], {"1": ["gap"]}, 10),
        # Speed bump: 10 each; a tile counts one however many bumps it holds (2 bumps: still 10).
        ([_tile(0, bumps=2), _tile(1, bumps=1)], {"0": ["speedbump"], "1": ["speedbump"]}, 20),
        ([_tile(0, bumps=2), _tile(1, bumps=1)], {"0": ["speedbump"]}, 10),
        # Intersection: 10 each, a tile with 2 counts 2 on the judge's one mark: (2 + 1) x 10 = 30.
        (
            [_tile(0, inter=2), _tile(1, inter=1)],
            {"0": ["intersection"], "1": ["intersection"]},
            30,
        ),
        ([_tile(0, inter=2), _tile(1, inter=1)], {"0": ["intersection"]}, 20),
        ([_tile(0, inter=2), _tile(1, inter=1)], {"1": ["intersection"]}, 10),
        # Ramp: 10 each ramp tile: 2 x 10 = 20, one: 10.
        ([_tile(0, ramp=True), _tile(1, ramp=True)], {"0": ["ramp"], "1": ["ramp"]}, 20),
        ([_tile(0, ramp=True), _tile(1, ramp=True)], {"1": ["ramp"]}, 10),
        # Obstacle: 20 each, 2 on a tile count 2: (2 + 1) x 20 = 60.
        ([_tile(0, obst=2), _tile(1, obst=1)], {"0": ["obstacle"], "1": ["obstacle"]}, 60),
        ([_tile(0, obst=2), _tile(1, obst=1)], {"0": ["obstacle"]}, 40),
        ([_tile(0, obst=2), _tile(1, obst=1)], {"1": ["obstacle"]}, 20),
        # Seesaw: 20 each: 2 x 20 = 40, one: 20.
        ([_tile(0, seesaw=1), _tile(1, seesaw=1)], {"0": ["seesaw"], "1": ["seesaw"]}, 40),
        ([_tile(0, seesaw=1), _tile(1, seesaw=1)], {"0": ["seesaw"]}, 20),
    ],
    ids=lambda v: v if isinstance(v, int) else None,
)
def test_each_ticked_item_pays_its_points_and_a_tile_with_several_counts_each(
    tiles, ticked, points
):
    # raw = item points + 5 (showed up); no victims: the multiplier is 1.
    assert _run(tiles, tiles=ticked) == (points + 5, points + 5)


def test_items_that_are_not_ticked_pay_nothing():
    tiles = [_tile(0, gaps=1, inter=2, obst=1, seesaw=1, ramp=True)]
    assert _run(tiles, tiles={}, showedUp=True) == (5, 5)


def test_all_the_items_together():
    # gap 10 + speed bump 10 + 2 intersections 20 + ramp 10 + 2 obstacles 40 + seesaw 20 = 110.
    tiles = [
        _tile(0, gaps=1, bumps=1),
        _tile(1, inter=2, ramp=True),
        _tile(2, obst=2, seesaw=1),
    ]
    ticked = {
        "0": ["gap", "speedbump"],
        "1": ["intersection", "ramp"],
        "2": ["obstacle", "seesaw"],
    }
    assert _run(tiles, tiles=ticked) == (115, 115)  # 110 + 5


@pytest.mark.parametrize(
    "lops, tile_points",
    [
        # per tile by lack of progress: [5, 3, 1, 0] (4 and more read as the last, 0).
        # stretches have 1 and 3 tiles.
        ([0, 0], 1 * 5 + 3 * 5),  # 20
        ([1, 0], 1 * 3 + 3 * 5),  # 18
        ([0, 1], 1 * 5 + 3 * 3),  # 14
        ([1, 2], 1 * 3 + 3 * 1),  # 6
        ([2, 2], 1 * 1 + 3 * 1),  # 4
        ([3, 0], 1 * 0 + 3 * 5),  # 15
        ([3, 3], 0),
        ([7, 12], 0),  # 4 and more: still 0, never negative
    ],
)
def test_stretches_pay_per_tile_by_lack_of_progress(lops, tile_points):
    # No exit: raw = stretch points + 5 (showed up, ticked: a run with 0 tile points has no other reason).
    assert _run(TWO_CP, tiles=BOTH_REACHED, LoPs=lops, showedUp=True) == (tile_points + 5,) * 2


@pytest.mark.parametrize(
    "ticked, tile_points",
    [
        # Stretches of 1 tile (path index 0 -> 1) and 3 tiles (1 -> 4), lop 0: 5 per tile, but a
        # stretch pays only when its checkpoint was reached (c_reach.out).
        (BOTH_REACHED, 1 * 5 + 3 * 5),
        ({"1": ["checkpoint"]}, 1 * 5),
        ({"4": ["checkpoint"]}, 3 * 5),
        ({}, 0),
    ],
)
def test_a_stretch_pays_only_when_its_checkpoint_was_reached(ticked, tile_points):
    # +5 showed up (the run showed up, or scored).
    assert _run(TWO_CP, tiles=ticked, LoPs=[0, 0], showedUp=True) == (tile_points + 5,) * 2


def test_a_checkpoint_not_reached_still_counts_its_lack_of_progress_in_the_exit_bonus():
    # Neither checkpoint reached, 2 lops on the first stretch: stretches pay 0; exit 60 - 5 x 2 = 50.
    assert _run(TWO_CP, tiles={}, LoPs=[2, 0], exitBonus=True) == (55, 55)


def test_the_tiles_after_the_last_checkpoint_pay_nothing():
    # 6 tiles, one checkpoint at path index 2: its stretch is 2 tiles (0 -> 2) = 10; the 3 tiles
    # after it have no stretch row: 10 + 5 = 15.
    tiles = [_tile(0), _tile(1), _tile(2, cp=True), _tile(3), _tile(4), _tile(5)]
    assert _run(tiles, tiles={"2": ["checkpoint"]}, LoPs=[0, 0]) == (15, 15)


def test_a_stretch_of_0_tiles_counts_as_1_tile_because_the_tiles_field_has_a_lowest_of_1():
    # A checkpoint on the first tile (path index 0) and another on index 2. Stretch rows: 0 tiles
    # (0 -> 0) and 2 tiles (0 -> 2). ``in_stretches``'s ``tiles`` field has Lowest 1, so the first row
    # reads 1 tile: (1 + 2) tiles x 5 per tile (lop 0) = 15, + 5 showed up = 20 (not 10 + 5 = 15).
    tiles = [_tile(0, cp=True), _tile(1), _tile(2, cp=True)]
    both = {"0": ["checkpoint"], "2": ["checkpoint"]}
    assert _run(tiles, tiles=both, LoPs=[0, 0, 0]) == (20, 20)


@pytest.mark.parametrize(
    "lops, raw",
    [
        # stretch points + exit bonus + 5, exit bonus = max(10, 60 - 5 x all the lops).
        ([0, 0], 20 + 60 + 5),  # 85
        ([1, 0], 18 + 55 + 5),  # 78
        ([0, 4], (1 * 5 + 3 * 0) + 40 + 5),  # 50: 60 - 5 x 4 = 40
        ([3, 3], 0 + 30 + 5),  # 35: 60 - 5 x 6 = 30
        ([5, 5], 0 + 10 + 5),  # 15: 60 - 5 x 10 = 10, exactly the floor
        ([6, 6], 0 + 10 + 5),  # 15: 60 - 60 = 0, raised to the floor 10
    ],
)
def test_exit_bonus_is_60_less_5_per_lack_of_progress_with_a_floor_of_10(lops, raw):
    assert _run(TWO_CP, tiles=BOTH_REACHED, LoPs=lops, exitBonus=True) == (raw, raw)


def test_the_exit_bonus_needs_the_exit_and_the_slot_after_the_last_checkpoint_costs_nothing():
    # Without the exit: only the stretches (20) and 5, however many lops: 20 + 5 = 25.
    assert _run(TWO_CP, tiles=BOTH_REACHED, LoPs=[0, 0], exitBonus=False) == (25, 25)
    # The lops slot past the last stretch is no stretch row, so it is not in add1: 85 as with 0.
    assert _run(TWO_CP, tiles=BOTH_REACHED, LoPs=[0, 0, 9], exitBonus=True) == (85, 85)
    # With no stretch at all the exit bonus is the full 60: 60 + 5.
    assert _run([_tile(0), _tile(1)], exitBonus=True) == (65, 65)


# A raw score of 65 (exit 60 + showed up 5) on a map without stretches shows the multiplier.
NO_STRETCH = [_tile(0), _tile(1)]


@pytest.mark.parametrize(
    "order, score",
    [
        ([], 65),  # 65 x 1.4^0 = 65
        (_order(LIVE), 91),  # 65 x 1.4 = 91
        (_order(LIVE, LIVE), 127),  # 65 x 1.96 = 127.4 -> 127
        # Dead victim after both live ones: "enough" (live before == 2) -> it counts too:
        (_order(LIVE, LIVE, DEAD), 178),  # 65 x 2.744 = 178.36 -> 178
        # Dead victim first (0 live before) or after one live (1 before): not equal to 2, no count.
        (_order(DEAD, LIVE, LIVE), 127),
        (_order(LIVE, DEAD, LIVE), 127),
        (_order(DEAD), 65),
        (_order(LIVE, DEAD), 91),
        # The map holds 1 dead victim: a second dead one is dropped before scoring (3 counted).
        (_order(LIVE, LIVE, DEAD, DEAD), 178),
    ],
)
def test_rescue_order_live_victims_count_and_a_dead_one_only_after_both_live_ones(order, score):
    assert _run(NO_STRETCH, exitBonus=True, rescueOrder=order) == (score, 65)


def test_a_victim_in_the_wrong_zone_counts_like_any_other():
    # There is no zone field in the graph: red or green, each live victim x1.4.
    # 65 x 1.4 x 1.4 = 127.4 -> 127; the dead one after them x1.4 again: 178.
    order = [
        {"victimType": LIVE, "zoneType": "RED"},
        {"victimType": LIVE, "zoneType": "GREEN"},
        {"victimType": DEAD, "zoneType": "RED"},
    ]
    assert _run(NO_STRETCH, exitBonus=True, rescueOrder=order) == (178, 65)


def _evaluate(**nodes):
    """Final result with values by node id (for ``list1``, which no judge screen field fills)."""
    return evaluate(LINE_2026, nodes)


LIVE_ROW = {"kind": "live"}
DEAD_ROW = {"kind": "dead"}


@pytest.mark.parametrize(
    "lops, factor_text, raw, score",
    [
        # list1 has one 1-tile row: pays [5, 3, 1, 0, ...][lop] and its lops go into the exit bonus
        # (60 - 5 x lop, floor 10) and the evacuation factor (1.4 - 0.05 x lop, floor 1.25).
        # raw = tile points + exit + 5; one live victim: score = raw x factor, half up.
        (0, "1.40", 5 + 60 + 5, 98),  # 70 x 1.4 = 98.0
        (1, "1.35", 3 + 55 + 5, 85),  # 63 x 1.35 = 85.05 -> 85
        (2, "1.30", 1 + 50 + 5, 73),  # 56 x 1.3 = 72.8 -> 73
        (3, "1.25", 0 + 45 + 5, 63),  # 50 x 1.25 = 62.5 -> 63 (a half rounds up, not to 62)
        (4, "1.25", 0 + 40 + 5, 56),  # 1.4 - 0.2 = 1.2, floor 1.25: 45 x 1.25 = 56.25 -> 56
        (9, "1.25", 0 + 15 + 5, 25),  # 60 - 45 = 15; 20 x 1.25 = 25.0
    ],
)
def test_the_evacuation_factor_drops_5_hundredths_per_lack_of_progress_to_1_25_rounding_half_up(
    lops, factor_text, raw, score
):
    result = _evaluate(list1=[{"tiles": 1, "lop": lops}], in_exit=True, in_order=[LIVE_ROW])
    assert (result.raw_score, result.score) == (raw, score), factor_text


def test_the_factor_is_taken_to_the_power_of_the_victims_that_count():
    # Two live victims, 1 lop on list1: raw = 3 + 55 + 5 = 63; factor 1.35^2 = 1.8225;
    # 63 x 1.8225 = 114.8175 -> 115.
    result = _evaluate(list1=[{"tiles": 1, "lop": 1}], in_exit=True, in_order=[LIVE_ROW] * 2)
    assert (result.raw_score, result.score) == (63, 115)
    # Two rows of list1, one lop each: tiles 3 + 3, lops 2 -> exit 50, factor 1.3: raw 6 + 50 + 5 = 61;
    # one live victim: 61 x 1.3 = 79.3 -> 79.
    rows = [{"tiles": 1, "lop": 1}] * 2
    result = _evaluate(list1=rows, in_exit=True, in_order=[LIVE_ROW])
    assert (result.raw_score, result.score) == (61, 79)


def test_the_final_score_is_the_product_rounded_half_up_and_raw_is_not_multiplied():
    # No tiles, no exit, showed up: raw = 5. 1 live: 7.0; 2: 5 x 1.96 = 9.8 -> 10; 3: 5 x 2.744 = 13.72 -> 14.
    for order, score in (
        (_order(LIVE), 7),
        (_order(LIVE, LIVE), 10),
        (_order(LIVE, LIVE, DEAD), 14),
    ):
        assert _run([], showedUp=True, rescueOrder=order) == (score, 5)


def test_everything_together_through_the_adapter():
    # Obstacle on tile 0 (ticked): 20. Stretches 1 and 3 tiles with lops [1, 0]: 1 x 3 + 3 x 5 = 18.
    # Exit: 60 - 5 x 1 = 55. Showed up 5. Raw = 20 + 18 + 55 + 5 = 98.
    # Victims live, live, dead: 3 count, 98 x 1.4^3 = 98 x 2.744 = 268.912 -> 269.
    tiles = [_tile(0, obst=1), *TWO_CP[1:]]
    tick = {"0": ["obstacle"], **BOTH_REACHED}
    result = _run(
        tiles, tiles=tick, LoPs=[1, 0], exitBonus=True, rescueOrder=_order(LIVE, LIVE, DEAD)
    )
    assert result == (269, 98)


def test_the_unbound_inputs_score_nothing_and_no_time():
    # "Stretch from last checkpoint" (list1) and "Time" (time1) have no bind: whatever the judge
    # sends they get their empty values, no extra points and no time.
    unbound = [n["id"] for n in LINE_2026["nodes"] if "binds" in n and not n["binds"]]
    assert sorted(unbound) == ["list1", "time1"]
    run_map = SimpleNamespace(definition=_definition(*TWO_CP))
    payload = {"tiles": BOTH_REACHED, "LoPs": [0, 0], "exitBonus": True}
    values, _log = line.observe(run_map, payload)
    result = evaluate(LINE_2026, inputs_by_binds(LINE_2026, values))
    assert (result.score, result.raw_score, result.time_seconds) == (85, 85, None)
    # Once something fills list1 it does count: a 2-tile stretch at lop 0 adds 2 x 5 = 10.
    filled = {**inputs_by_binds(LINE_2026, values), "list1": [{"tiles": 2, "lop": 0}]}
    assert evaluate(LINE_2026, filled).raw_score == 95
