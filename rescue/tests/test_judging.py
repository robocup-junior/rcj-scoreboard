"""Unit tests for ``rescue.judging``'s ported per-league scoring formulas.

Pure-function tests only -- no Django test client, no DB. Each league owns
its own section below (hand-derived expected scores, source line citations
in each test's docstring/comment); shared module, please append new
sections rather than editing another league's.
"""

import pytest

from rescue.judging import calculate_line_score, calculate_maze_score, calculate_simulation_score

# ---------------------------------------------------------------------------
# Rescue Simulation (calculate_simulation_score)
#
# Unlike Line/Maze, the source CMS has no event-driven formula for
# Simulation -- see calculate_simulation_score's docstring in judging.py for
# the full finding. These scenarios hand-verify the two numeric rules the
# source *does* enforce around the judge's raw score/time entry.
# ---------------------------------------------------------------------------


def test_simulation_plain_entry_passes_through_unclamped():
    """A normal run: nothing near either clamp boundary.

    7:23 = 443s, well under the 600s cap; -1000 <= 340.
    Expect a straight passthrough: raw_score == score == 340,
    time_seconds == 7*60+23 == 443.
    """
    result = calculate_simulation_score(score=340, minutes=7, seconds=23)
    assert result == {"raw_score": 340, "score": 340, "time_seconds": 443}


def test_simulation_score_floor_clamps_at_minus_1000():
    """Source: models/simRun.js:24 -- ``score: {type: Number, min: -1000}``.

    A judge fat-fingering a large penalty (-1500) must not persist below
    the schema's floor; the DB-level clamp becomes this function's job
    since the Django ``RescueRun.score`` field itself has no validator.
    """
    result = calculate_simulation_score(score=-1500, minutes=3, seconds=0)
    assert result == {"raw_score": -1000, "score": -1000, "time_seconds": 180}


def test_simulation_time_clamps_to_600_seconds_by_default():
    """Source: simulation_2026.js:129-144 auto-stops the running stopwatch
    at 600s (10:00); models/simRun.js caps minutes at 10.

    12:30 = 750s entered with no explicit cap -> clamped to 600.
    """
    result = calculate_simulation_score(score=200, minutes=12, seconds=30)
    assert result == {"raw_score": 200, "score": 200, "time_seconds": 600}


def test_simulation_time_at_exactly_600_seconds_is_kept():
    result = calculate_simulation_score(score=50, minutes=10, seconds=0)
    assert result == {"raw_score": 50, "score": 50, "time_seconds": 600}


# ---------------------------------------------------------------------------
# Rescue Line (calculate_line_score)
#
# Source: rcj-rescue-cms-1/helper/scoreCalculatorRules/2026.js:8-95
# (calculateLineScore). Each scenario hand-derives the expected
# raw_score/score/multiplier by walking the same arithmetic the source
# performs, line by line, in the docstring/comments below.
# ---------------------------------------------------------------------------


def test_line_clean_run_two_checkpoints_no_lops_no_victims():
    """5 tiles (indices 0-4), checkpoints (scored) at index 1 and index 4.

    Checkpoint @1: tileCount = 1-0 = 1, LoPs[0]=0 -> max(1*(5-0),0)*1 = 5.
        lastCheckpointTile=1, checkpointCount=1.
    Checkpoint @4: tileCount = 4-1 = 3, LoPs[1]=0 -> max(3*5,0)*1 = 15.
    raw score before baseline = 5+15 = 20.
    No rescueOrder -> multiplier stays 1.0.
    No exitBonus. score(20) > 0 -> +5 baseline = 25.
    final_score = round(25 * 1.0) = 25.
    """
    tiles = [
        {},
        {"scoredItems": [{"item": "checkpoint", "scored": 1}]},
        {},
        {},
        {"scoredItems": [{"item": "checkpoint", "scored": 1}]},
    ]
    result = calculate_line_score(
        lops=[0, 0],
        tiles=tiles,
        rescue_order=[],
        evacuation_area_lop_index=0,
        live_victim_count=0,
        exit_bonus=False,
        showed_up=False,
    )
    assert result == {"raw_score": 25, "score": 25, "multiplier": 1.0}


def test_line_high_lops_floor_checkpoint_score_at_zero():
    """Same 5-tile/2-checkpoint layout, but LoPs=[3, 0]: the first
    checkpoint's naive tileCount*5 would go negative and must floor at 0,
    while the second (LoPs[1]=0) is unaffected -- proves the
    ``max(..., 0)`` floor triggers per-segment, not globally.

    Checkpoint @1: tileCount=1, 5-2*3 = -1, max(1*-1,0) = 0 -> +0.
    Checkpoint @4: tileCount=3, 5-2*0 = 5, max(3*5,0) = 15 -> +15.
    raw score = 0+15 = 15 -> >0 so +5 baseline = 20.
    final_score = round(20 * 1.0) = 20.
    """
    tiles = [
        {},
        {"scoredItems": [{"item": "checkpoint", "scored": 1}]},
        {},
        {},
        {"scoredItems": [{"item": "checkpoint", "scored": 1}]},
    ]
    result = calculate_line_score(
        lops=[3, 0],
        tiles=tiles,
        rescue_order=[],
        evacuation_area_lop_index=0,
        live_victim_count=0,
        exit_bonus=False,
        showed_up=False,
    )
    assert result == {"raw_score": 20, "score": 20, "multiplier": 1.0}


def test_line_multiplier_exact_value_two_correctly_evacuated_victims():
    """No tiles (score comes only from the +5 showedUp baseline) so the
    multiplier's numeric value can be checked in isolation.

    map.victims.live = 1, EvacuationAreaLoPIndex = 0, LoPs = [1].

    Victim 1: LIVE+GREEN. Not skipped (skip rules are LIVE+RED,
        DEAD+GREEN, DEAD-before-all-live-found only).
        multiplier *= max(1400-50*1, 1250) = max(1350,1250) = 1350.
        error *= 1000 -> error=1000. liveCount -> 1.
    Victim 2: DEAD+RED, liveCount(1) == map.victims.live(1) -> NOT skipped
        (the *only* valid non-skip DEAD combo -- DEAD+GREEN is *always*
        skipped per 2026.js:62 regardless of liveCount).
        multiplier *= 1350 -> 1350*1350 = 1_822_500.
        error *= 1000 -> error = 1_000_000.
    multiplier /= error -> 1_822_500 / 1_000_000 = 1.8225 exactly.

    showed_up=True -> raw_score = 5 (no tiles scored).
    final_score = round(5 * 1.8225) = round(9.1125) = 9.
    """
    rescue_order = [
        {"victimType": "LIVE", "zoneType": "GREEN"},
        {"victimType": "DEAD", "zoneType": "RED"},
    ]
    result = calculate_line_score(
        lops=[1],
        tiles=[],
        rescue_order=rescue_order,
        evacuation_area_lop_index=0,
        live_victim_count=1,
        exit_bonus=False,
        showed_up=True,
    )
    assert result["multiplier"] == 1.8225
    assert result == {"raw_score": 5, "score": 9, "multiplier": 1.8225}


def test_line_exit_bonus_and_implicit_showed_up_baseline():
    """6 tiles (indices 0-5), one checkpoint at index 2, exitBonus=True,
    showed_up=False (baseline must still apply implicitly since score>0).

    Checkpoint @2: tileCount=2-0=2, LoPs[0]=0 -> max(2*5,0)*1 = 10.
        lastCheckpointTile=2, checkpointCount=1.
    total_lops = sum([0,0]) = 0.
    exitBonus base: max(60-5*0, 0) = 60 -> score = 10+60 = 70.
    exitBonus tile-run: tileCount = len(tiles)-lastCheckpointTile-1
        = 6-2-1 = 3, LoPs[checkpointCount=1]=0 -> max(3*5,0) = 15.
        score = 70+15 = 85.
    showed_up=False but score(85) > 0 -> implicit +5 baseline = 90.
    No rescueOrder -> multiplier=1.0. final_score = round(90*1.0) = 90.
    """
    tiles = [
        {},
        {},
        {"scoredItems": [{"item": "checkpoint", "scored": 1}]},
        {},
        {},
        {},
    ]
    result = calculate_line_score(
        lops=[0, 0],
        tiles=tiles,
        rescue_order=[],
        evacuation_area_lop_index=0,
        live_victim_count=0,
        exit_bonus=True,
        showed_up=False,
    )
    assert result == {"raw_score": 90, "score": 90, "multiplier": 1.0}


def test_line_intersection_obstacle_seesaw_use_count_multiplier():
    """Sanity check on the count-multiplied item kinds (2026.js:37-51):
    intersection/ramp = 10*scored*count, obstacle/seesaw = 20*scored*count,
    gap/speedbump = 10*scored (count ignored). One tile carries one of
    each, no checkpoints/victims/exit bonus involved.

    intersection: 10*1*2 = 20
    obstacle:     20*1*3 = 60
    seesaw:       20*1*1 = 20
    gap:          10*1   = 10
    speedbump:    10*1   = 10
    ramp:         10*1*4 = 40
    raw sum = 20+60+20+10+10+40 = 160 -> >0 so +5 baseline = 165.
    """
    tiles = [
        {
            "scoredItems": [
                {"item": "intersection", "scored": 1, "count": 2},
                {"item": "obstacle", "scored": 1, "count": 3},
                {"item": "seesaw", "scored": 1, "count": 1},
                {"item": "gap", "scored": 1},
                {"item": "speedbump", "scored": 1},
                {"item": "ramp", "scored": 1, "count": 4},
            ]
        },
    ]
    result = calculate_line_score(
        lops=[],
        tiles=tiles,
        rescue_order=[],
        evacuation_area_lop_index=0,
        live_victim_count=0,
        exit_bonus=False,
        showed_up=False,
    )
    assert result == {"raw_score": 165, "score": 165, "multiplier": 1.0}


@pytest.mark.parametrize(
    ("checkpoint_index", "raw_score", "score"),
    [
        # 30 * 1.35 = 40.5: JS Math.round gives 41; Python round() gave 40.
        (5, 30, 41),
        # 20 * 1.35 = 27 (an exact integer product) stays 27.
        (3, 20, 27),
    ],
)
def test_line_final_score_rounds_halves_up_like_js_math_round(checkpoint_index, raw_score, score):
    """2026.js:85 uses ``Math.round(score * multiplier)``, which rounds .5 up.

    One checkpoint at ``checkpoint_index`` with no LoPs scores
    ``checkpoint_index * 5``, plus the +5 baseline = ``raw_score``. One LIVE
    victim in GREEN with 1 LoP at the evacuation area: multiplier =
    max(1400 - 50*1, 1250) / 1000 = 1.35.
    """
    tiles = [{} for _ in range(checkpoint_index)]
    tiles.append({"scoredItems": [{"item": "checkpoint", "scored": 1}]})
    result = calculate_line_score(
        lops=[0, 1],
        tiles=tiles,
        rescue_order=[{"victimType": "LIVE", "zoneType": "GREEN"}],
        evacuation_area_lop_index=1,
        live_victim_count=1,
        exit_bonus=False,
        showed_up=False,
    )
    assert result == {"raw_score": raw_score, "score": score, "multiplier": 1.35}


# ---------------------------------------------------------------------------
# Rescue Maze (calculate_maze_score)
#
# Source: rcj-rescue-cms-1/helper/scoreCalculatorRules/2026.js:102-294
# (calculateMazeScore). Each `tiles[]` element is a merged static-tile +
# judge-event record -- see calculate_maze_score's docstring in judging.py
# for the exact per-key contract. Expected scores are hand-derived by
# walking the same arithmetic the source performs, documented inline.
# ---------------------------------------------------------------------------


def test_maze_clean_run_no_victims_no_lops():
    """No tiles scored at all: every accumulator stays at its zero value,
    including the reliability bonus (0+0+0-0=0, not negative)."""
    result = calculate_maze_score(
        lops=0,
        tiles=[],
        exit_bonus=False,
        misidentification=0,
    )
    assert result == {"score": 0, "victims": [], "kits": 0}


def test_maze_terrain_scoring_and_reliability_bonus_from_blue_visit():
    """One tile with every non-victim scorable item hit once: checkpoint
    (+10), speedbump (+5), ramp (+10, also counts toward ramp_navigation),
    steps (+10, also counts toward stairs_navigation), and a single blue
    visit (+max(0, 40 - 1*10)=30, also counts blueTilesVisited=1 since
    exactly 1 visit). No victims/kits, LoPs=0, so the reliability bonus is
    just blueTilesVisited*10=10 (not floored -- it's already positive).
    Total: 10+5+10+10+30+10 = 75."""
    tile = {
        "checkpoint": True,
        "scored_checkpoint": True,
        "speedbump": True,
        "scored_speedbump": True,
        "ramp": True,
        "scored_ramp": True,
        "steps": True,
        "scored_steps": True,
        "blue": True,
        "blue_visits": 1,
    }
    result = calculate_maze_score(lops=0, tiles=[tile], exit_bonus=False, misidentification=0)
    assert result == {"score": 75, "victims": [], "kits": 0}


def test_maze_kit_threshold_one_kit_ten_points_two_kits_thirty_points():
    """A single PHI victim (max 2 kits), floating (is_linear=False, so the
    letter-victim branch scores +15). 1 kit dropped -> kits_by_victim={1}
    -> kit_score=+10 exactly (not +10*1 generalized -- it's the step
    function): victim(15) + kit(10) + reliability(1*10 victim +1*10 kit
    -0 LoPs=20) = 45. Delivering a 2nd kit to the SAME victim jumps
    kits_by_victim to {2} -> kit_score=+30 (not +20): victim(15) +
    kit(30) + reliability(1*10 +2*10 -0=30) = 75. This demonstrates the
    exact 10-vs-30 threshold, not a linear 10-per-kit formula."""
    one_kit_tile = {
        "victims": {"top": "PHI"},
        "scored_victims": {"top": True},
        "rescue_kits": {"top": 1},
        "is_linear": False,
    }
    one_kit = calculate_maze_score(
        lops=0, tiles=[one_kit_tile], exit_bonus=False, misidentification=0
    )
    assert one_kit == {"score": 45, "victims": [{"type": "PHI", "count": 1, "kits": 1}], "kits": 1}

    two_kit_tile = {
        "victims": {"top": "PHI"},
        "scored_victims": {"top": True},
        "rescue_kits": {"top": 2},
        "is_linear": False,
    }
    two_kits = calculate_maze_score(
        lops=0, tiles=[two_kit_tile], exit_bonus=False, misidentification=0
    )
    assert two_kits == {"score": 75, "victims": [{"type": "PHI", "count": 1, "kits": 2}], "kits": 2}


def test_maze_high_lops_floor_reliability_bonus_at_zero():
    """One linear (is_linear=True) PHI victim scored, no kits dropped:
    victim score = +5 (letter + linear). With LoPs=0 the reliability bonus
    is 1*10 - 0*15 = 10 (score 15 total). With LoPs=10 the same bonus
    computes to 1*10 - 10*15 = -140, which the source floors at 0 instead
    of letting it drag the score negative -- score stays 5, not -135."""
    tile = {
        "victims": {"top": "PHI"},
        "scored_victims": {"top": True},
        "rescue_kits": {"top": 0},
        "is_linear": True,
    }
    no_lops = calculate_maze_score(lops=0, tiles=[tile], exit_bonus=False, misidentification=0)
    assert no_lops == {"score": 15, "victims": [{"type": "PHI", "count": 1, "kits": 0}], "kits": 0}

    high_lops = calculate_maze_score(lops=10, tiles=[tile], exit_bonus=False, misidentification=0)
    assert high_lops == {"score": 5, "victims": [{"type": "PHI", "count": 1, "kits": 0}], "kits": 0}


def test_maze_misidentification_penalty_never_drives_score_negative():
    """A single scored checkpoint (score=10, no LoPs/victims/blue so the
    reliability bonus is exactly 0 either way). misidentification=1 costs
    min(1*5, 10)=5 (partial, score=5); misidentification=5 would cost
    min(25, 10)=10 if uncapped that's -15, but the source clamps the
    penalty to the score itself -- final score is exactly 0, never
    negative."""
    tile = {"checkpoint": True, "scored_checkpoint": True}

    partial = calculate_maze_score(lops=0, tiles=[tile], exit_bonus=False, misidentification=1)
    assert partial == {"score": 5, "victims": [], "kits": 0}

    capped = calculate_maze_score(lops=0, tiles=[tile], exit_bonus=False, misidentification=5)
    assert capped == {"score": 0, "victims": [], "kits": 0}


def test_maze_cognitive_harmed_victim_with_exit_bonus():
    """A "Cognitive" target with rings summing to total=2 ("Harmed" per
    RESCUE_MAZE_COGNITIVE_STATUS_BY_TOTAL, max 2 kits), floating
    (is_linear=False -> non-letter branch +30), both kits delivered
    (kit_score=+30). total_victim_count=1, rescue_kits_total=2 ->
    reliability = 1*10 + 2*10 - 0*15 = 30. exitBonus adds
    1*10 (SVI) + 0 (SBV) + 0 (SSN) + 0 (SRN) = 10. Total:
    30(victim) + 30(kit) + 30(reliability) + 10(exit) = 100. The victim
    type key carries the ring-derived status suffix, "Cognitive:harmed"."""
    tile = {
        "victims": {"top": "Cognitive"},
        "cognitive_rings": {
            "top": {"ring1": "B", "ring2": "Y", "ring3": "Y", "ring4": "Y", "ring5": "Y"}
        },
        "scored_victims": {"top": True},
        "rescue_kits": {"top": 2},
        "is_linear": False,
    }
    result = calculate_maze_score(lops=0, tiles=[tile], exit_bonus=True, misidentification=0)
    assert result == {
        "score": 100,
        "victims": [{"type": "Cognitive:harmed", "count": 1, "kits": 2}],
        "kits": 2,
    }
