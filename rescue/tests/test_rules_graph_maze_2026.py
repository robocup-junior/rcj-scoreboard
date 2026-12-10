"""Rescue Maze 2026 as built in the rule builder, one test per scoring rule, worked out by hand.

The expected values come from reading the bundled graph (``rcj-rule-sets.json``), not from running
it. Trace of the graph, with the ids used in the comments (V = identified victims, K = rescue
kits paid, B1 = blue tiles visited once, lop = lack of progress):

* items: checkpoint 10, speed bump 5, ramp 10, stair 10 for each ticked tile
* victims (``in_victims`` rows, only the identified ones, ``add1``): a smiley victim (a letter
  victim: PHI, PSI, OMEGA) pays 5 on a linear tile and 15 on a floating one, a cognitive victim 10
  and 30
* kits (``add3``): a harmed victim pays ``lookup [0, 10, 30]`` of min(kits, 2), a stable one 10
  for min(kits, 1); an unharmed one pays nothing and nor does an unidentified one
* blue tiles (``t_blue.pick``): ``lookup [0, 30, 20, 10, 0]`` by visits, 4 or more reads 0
* reliability bonus ``fl_rel`` = max(0, 10 x V + 10 x K - 15 x lop + 10 x B1), K counts min(kits, 2)
  of a harmed and min(kits, 1) of a stable identified victim
* exit bonus ``c_exit`` (only with the exit) = 10 x V + 10 x B1 + 5 x stairs ticked + 5 x ramps ticked
* misidentifications ``de_misid`` = -5 each
* ``sum_all`` ("Total") adds all of them; ``max1`` = max(Total, 0) is the score; ``time1`` has no bind

The adapter is the real one (``maze.observe``): the map says which tiles hold what, the payload
what the judge ticked.
"""

from types import SimpleNamespace

import pytest

from rescue.rules.adapters import maze
from rescue.tests.test_rules_graph_parity import BUNDLED, score_with_graph

MAZE_2026 = BUNDLED["Rescue Maze 2026"]

# Cognitive targets: rings K -2, R -1, Y 0, G 1, B 2; the sum is the status.
HARMED, STABLE, UNHARMED, DUMMY = "BYYYY", "GYYYY", "YYYYY", "KYYYY"  # 2, 1, 0, -2


def _tile(*, linear=True, **tile):
    """A map tile; ``top`` is the one victim edge: a letter (PHI, PSI, OMEGA) or rings. ``linear``
    says where ``_map`` puts it: next to the outer wall (linear) or in the middle (floating)."""
    top = tile.pop("top", None)
    if top:
        letter = top in ("PHI", "PSI", "OMEGA")
        tile["victims"] = {"top": top if letter else "Cognitive"}
        if not letter:
            rings = {f"ring{i}": c for i, c in enumerate(top, 1)}
            tile["cognitiveTargets"] = {"top": {"rings": rings}}
    return {"tile": tile, "linear": linear}


def _key(i, linear=True):
    """The i-th tile of a map: in the top row, along the outer wall, or in the middle row. From
    x = 5 on, as the start tile's walls also make the tiles at its diagonal linear."""
    return f"{5 + 2 * i},{1 if linear else 3},0"


def _map(*tiles):
    """A 3-row maze with its outer wall and the start tile in a corner. A tile in the top row is
    linear (next to the outer wall, which the start tile's walls join), one in the middle row is
    floating (no wall near it): the walls decide, as in the real map."""
    width = len(tiles) + 4
    cells = {"1,1,0": {"tile": {}}}
    for x in range(1, 2 * width, 2):
        cells[f"{x},0,0"] = cells[f"{x},6,0"] = {"isWall": True}
    for y in (1, 3, 5):
        cells[f"0,{y},0"] = cells[f"{2 * width},{y},0"] = {"isWall": True}
    cells.update({_key(i, t["linear"]): {"tile": t["tile"]} for i, t in enumerate(tiles)})
    return SimpleNamespace(
        definition={
            "name": "M",
            "width": width,
            "length": 3,
            "height": 1,
            "leagueType": "standard",
            "startTile": {"x": 1, "y": 1, "z": 0},
            "cells": cells,
        }
    )


def _score(tiles, events=None, **payload):
    """The final score of a run on the map of ``tiles``; ``events`` is the judge's per-tile marks."""
    payload["tiles"] = {_key(i, tiles[i]["linear"]): e for i, e in (events or {}).items()}
    return score_with_graph(maze, _map(*tiles), payload, MAZE_2026)[0]


def _victim(top, *, kits=0, scored=True):
    return {"scored_victims": {"top": scored}, "rescue_kits": {"top": kits}}


def _one(top, LoPs=0, linear=True, **marks):
    """Score of one victim tile with the victim marked as given."""
    return _score([_tile(top=top, linear=linear)], {0: _victim(top, **marks)}, LoPs=LoPs)


@pytest.mark.parametrize(
    "flag, ticked, points",
    [
        ("checkpoint", 1, 10),
        ("checkpoint", 2, 20),  # of 3 checkpoints
        ("speedbump", 1, 5),
        ("speedbump", 2, 10),
        ("ramp", 1, 10),
        ("steps", 1, 10),
    ],
)
def test_each_ticked_tile_item_pays_its_points(flag, ticked, points):
    tiles = [_tile(**{flag: True}) for _ in range(3)]
    events = {i: {f"scored_{flag}": True} for i in range(ticked)}
    assert _score(tiles, events) == points


def test_items_that_are_not_ticked_pay_nothing():
    tiles = [_tile(checkpoint=True, speedbump=True, ramp=True, steps=True)]
    assert _score(tiles, {0: {}}) == 0
    assert _score(tiles) == 0
    # All four ticked: 10 + 5 + 10 + 10 = 35.
    all_four = {f"scored_{f}": True for f in ("checkpoint", "speedbump", "ramp", "steps")}
    assert _score(tiles, {0: all_four}) == 35


@pytest.mark.parametrize(
    "top, linear, score",
    [
        # add1 (5 / 15 smiley, 10 / 30 cognitive) + 10 for the identified victim (reliability).
        ("PHI", True, 5 + 10),
        ("PHI", False, 15 + 10),
        ("PSI", True, 5 + 10),  # PSI and OMEGA are smileys too
        ("OMEGA", False, 15 + 10),
        (UNHARMED, True, 10 + 10),  # a cognitive victim
        (UNHARMED, False, 30 + 10),
        (HARMED, True, 10 + 10),  # kits not deployed: no kit points
        (DUMMY, False, 30 + 10),
    ],
)
def test_a_victim_pays_by_type_and_tile_and_10_for_being_identified(top, linear, score):
    assert _one(top, linear=linear) == score


def test_a_victim_that_is_not_identified_pays_nothing():
    assert _one("PHI", scored=False) == 0
    assert _one(HARMED, scored=False, kits=2) == 0  # kits of an unidentified victim pay nothing


def test_several_victims_add_up():
    # Smiley linear 5, smiley floating 15, cognitive linear 10, cognitive floating 30 = 60;
    # reliability 4 x 10 = 40.
    tops = ["PHI", "PHI", UNHARMED, UNHARMED]
    tiles = [_tile(top=t, linear=i in (0, 2)) for i, t in enumerate(tops)]
    events = {i: _victim(t) for i, t in enumerate(tops)}
    assert _score(tiles, events) == 100


@pytest.mark.parametrize(
    "top, kits, score",
    [
        # Harmed: kit points lookup [0, 10, 30][min(kits, 2)], 10 reliability per kit (same min).
        ("PHI", 1, 5 + 10 + 10 + 10),  # add1 5, victim 10, 1 kit 10, kit points 10 = 35
        ("PHI", 2, 5 + 10 + 20 + 30),  # kits 2 x 10 = 20, kit points 30 = 65
        ("PHI", 3, 5 + 10 + 20 + 30),  # a third kit is not paid: min(3, 2) = 2 = 65
        (HARMED, 2, 10 + 10 + 20 + 30),  # a cognitive harmed victim linear: 70
        # Stable: min(kits, 1) kits, 10 each as kit points and 10 in the reliability bonus.
        ("PSI", 1, 5 + 10 + 10 + 10),  # 35
        ("PSI", 2, 5 + 10 + 10 + 10),  # min(2, 1) = 1: 35
        (STABLE, 1, 10 + 10 + 10 + 10),  # 40
        # Unharmed or dummy: no kit is paid.
        ("OMEGA", 2, 5 + 10),
        (UNHARMED, 2, 10 + 10),
        (DUMMY, 2, 10 + 10),
        ("PHI", 0, 5 + 10),
    ],
)
def test_rescue_kits_are_paid_by_the_state_of_the_victim_and_capped_at_2_and_1(top, kits, score):
    assert _one(top, kits=kits) == score


def test_the_kits_of_all_victims_are_paid_with_no_limit_for_the_whole_run():
    # No total cap: five harmed victims with 2 kits each pay 5 x 65 = 325.
    tiles = [_tile(top="PHI") for _ in range(5)]
    events = {i: _victim("PHI", kits=2) for i in range(5)}
    assert _score(tiles, events) == 325


@pytest.mark.parametrize(
    "visits, score",
    [
        # lookup [0, 30, 20, 10, 0] by visits; 10 more for the first visit (reliability bonus).
        (0, 0),
        (1, 30 + 10),
        (2, 20),
        (3, 10),
        (4, 0),
        (9, 0),  # past the end of the list: the last value, 0
    ],
)
def test_a_blue_tile_pays_30_20_10_by_visit_and_10_more_for_the_first_visit(visits, score):
    assert _score([_tile(blue=True)], {0: {"blue_visits": visits}}) == score


def test_blue_tiles_add_up():
    # Visits 1 and 2: 30 + 20 = 50, one first visit 10 = 60.
    tiles = [_tile(blue=True), _tile(blue=True)]
    assert _score(tiles, {0: {"blue_visits": 1}, 1: {"blue_visits": 2}}) == 60
    # Visits 1 and 1: 60 + 2 x 10 = 80.
    assert _score(tiles, {0: {"blue_visits": 1}, 1: {"blue_visits": 1}}) == 80


def _full_run(**extra):
    tiles = [_tile(top="PHI"), _tile(blue=True), _tile(steps=True, ramp=True, checkpoint=True)]
    events = {
        0: _victim("PHI"),  # 5 + 10
        1: {"blue_visits": 1},  # 30 + 10
        2: {"scored_steps": True, "scored_ramp": True, "scored_checkpoint": True},  # 10 + 10 + 10
    }
    return _score(tiles, events, **extra)


def test_the_exit_bonus_needs_the_exit_and_repeats_victims_blue_tiles_stairs_and_ramps():
    assert _full_run() == 85  # 15 + 40 + 30
    assert _full_run(exitBonus=False) == 85
    # With the exit: 10 per victim + 10 per first-visit blue tile + 5 per stair + 5 per ramp = 30.
    assert _full_run(exitBonus=True) == 115
    # Nothing ticked: the exit pays nothing.
    assert _score([_tile(steps=True)], {}, exitBonus=True) == 0


def test_the_exit_bonus_counts_only_the_stairs_and_ramps_that_are_ticked():
    tiles = [_tile(steps=True), _tile(steps=True), _tile(ramp=True)]
    # Stairs ticked on 1 of 2 tiles: 10 + exit 5 x 1; the ramp is not ticked: 0 + 0.
    assert _score(tiles, {0: {"scored_steps": True}}, exitBonus=True) == 15


@pytest.mark.parametrize(
    "lops, score",
    [
        # One identified smiley victim: add1 5, reliability max(0, 10 - 15 x lop).
        (0, 5 + 10),
        (1, 5 + 0),  # 10 - 15 = -5 floors at 0, the 5 stays
        (4, 5 + 0),
    ],
)
def test_lack_of_progress_takes_15_off_the_reliability_bonus_which_stays_at_0(lops, score):
    assert _one("PHI", LoPs=lops) == score


def test_lack_of_progress_with_a_bigger_reliability_bonus_and_no_other_cost():
    # PHI with 2 kits, linear: add1 5, kit points 30; reliability 10 + 20 = 30 less 15 x lop.
    assert _one("PHI", kits=2) == 65
    tiles = [_tile(top="PHI")]
    events = {0: _victim("PHI", kits=2)}
    assert _score(tiles, events, LoPs=1) == 5 + 30 + 15  # reliability 30 - 15 = 15: 50
    assert _score(tiles, events, LoPs=2) == 5 + 30 + 0  # 30 - 30 = 0: 35
    assert _score(tiles, events, LoPs=3) == 5 + 30 + 0  # -15 floors at 0: 35
    # Lack of progress costs no checkpoint points and no exit bonus: 10 + 0 + 0.
    assert _score([_tile(checkpoint=True)], {0: {"scored_checkpoint": True}}, LoPs=5) == 10
    exit_run = _full_run(exitBonus=True, LoPs=2)
    # Reliability 10 + 10 = 20 - 30 = -10 floors at 0; the rest 5 + 30 + 30 = 65; exit 30: 95.
    assert exit_run == 95


def test_each_misidentified_victim_takes_5_off():
    cp = [_tile(checkpoint=True)] * 5
    ticked = {i: {"scored_checkpoint": True} for i in range(5)}
    assert _score(cp, ticked) == 50
    assert _score(cp, ticked, misidentification=1) == 45
    assert _score(cp, ticked, misidentification=3) == 35  # 50 - 15


def test_the_score_never_goes_below_0():
    # Three misidentifications and no points: -15 floors at 0.
    assert _score([_tile()], misidentification=3) == 0
    # One checkpoint (10) less 3 x 5 = -5 floors at 0.
    assert (
        _score([_tile(checkpoint=True)], {0: {"scored_checkpoint": True}}, misidentification=3) == 0
    )


def test_the_two_old_fixture_cases_both_score_0():
    # 200 misidentifications and no points: -1000 -> 0.
    assert _score([_tile()], misidentification=200) == 0
    # 20 checkpoints (200) and a speed bump (5) = 205 points, minus 200 x 5 = 1000: -795 -> 0.
    tiles = [_tile(checkpoint=True) for _ in range(20)] + [_tile(speedbump=True)]
    events = {i: {"scored_checkpoint": True} for i in range(20)} | {20: {"scored_speedbump": True}}
    assert _score(tiles, events) == 205
    assert _score(tiles, events, misidentification=200) == 0


def test_the_unbound_time_gives_no_time_whatever_the_judge_sends():
    # ``time1`` ("Time") has no bind yet: the run has no time.
    run_map = _map(_tile(checkpoint=True))
    payload = {"tiles": {_key(0): {"scored_checkpoint": True}}, "minutes": 3, "seconds": 20}
    assert score_with_graph(maze, run_map, payload, MAZE_2026) == (10, 10, None)
    assert [n["id"] for n in MAZE_2026["nodes"] if "binds" in n and not n["binds"]] == ["time1"]
