"""Unit tests for rescue.schedule_generator (pure, no DB)."""

import random
from datetime import UTC, datetime
from itertools import pairwise
from zoneinfo import ZoneInfo

import pytest

from rescue.schedule_generator import (
    SCHEDULE_MODE_FIXED_MAP,
    SCHEDULE_MODE_SCRAMBLED,
    generate_schedule,
    validate_schedule_inputs,
)


def test_validate_requires_teams_rounds_fields():
    with pytest.raises(ValueError, match="at least one team"):
        validate_schedule_inputs(teams=[], rounds=["R1"], fields=["F1"], maps=["M1"], days=1)


def test_validate_requires_maps():
    with pytest.raises(ValueError, match="at least one map"):
        validate_schedule_inputs(teams=["A"], rounds=["R1"], fields=["F1"], maps=[], days=1)


def test_validate_rounds_must_match_maps_count():
    with pytest.raises(ValueError, match="rounds must match"):
        validate_schedule_inputs(
            teams=["A"], rounds=["R1", "R2"], fields=["F1"], maps=["M1"], days=2
        )


def test_validate_rounds_must_be_divisible_by_fields():
    with pytest.raises(ValueError, match="divisible by"):
        validate_schedule_inputs(
            teams=["A"],
            rounds=["R1", "R2", "R3"],
            fields=["F1", "F2"],
            maps=["M1", "M2", "M3"],
            days=1,
        )


def test_validate_days_must_equal_rounds_over_fields():
    with pytest.raises(ValueError, match=r"Selected days \(1\) must equal rounds / fields \(2\)"):
        validate_schedule_inputs(
            teams=["A"],
            rounds=["R1", "R2", "R3", "R4"],
            fields=["F1", "F2"],
            maps=["M1", "M2", "M3", "M4"],
            days=1,
        )


def _base_kwargs(**overrides):
    kwargs = dict(
        teams=["A", "B", "C", "D"],
        rounds=["R1", "R2", "R3", "R4"],
        fields=["F1", "F2"],
        maps=["M1", "M2", "M3", "M4"],
        days=2,
        slot_minutes=12,
        small_break_multiplier=3,
        lunch_minutes=90,
        start_time=datetime(2026, 7, 17, 9, 0),
        rng=random.Random(42),
    )
    kwargs.update(overrides)
    return kwargs


def test_generate_schedule_every_team_plays_every_map_once_scrambled():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_SCRAMBLED))
    by_team = {}
    for run in runs:
        by_team.setdefault(run.team_name, set()).add(run.map_name)
    for team in ["A", "B", "C", "D"]:
        assert by_team[team] == {"M1", "M2", "M3", "M4"}, by_team[team]


def test_generate_schedule_fixed_map_uses_one_map_per_round_for_every_field():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_FIXED_MAP))
    by_round_map = {}
    for run in runs:
        by_round_map.setdefault(run.round_name, set()).add(run.map_name)
    for round_name, maps_used in by_round_map.items():
        assert len(maps_used) == 1, (round_name, maps_used)


def test_generate_schedule_field_slots_share_start_time_within_a_round():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_SCRAMBLED))
    by_round = {}
    for run in runs:
        by_round.setdefault(run.round_name, []).append(run)
    for round_runs in by_round.values():
        # 2 fields, 4 teams -> 2 teams per field slot; within one round the
        # two fields' first slot share a start time.
        first_slot_times = {r.start_time for r in round_runs[:2]}
        assert len(first_slot_times) == 1


def test_generate_schedule_raises_on_invalid_input():
    with pytest.raises(ValueError):
        generate_schedule(**_base_kwargs(rounds=["R1"]))


def test_generate_schedule_run_count_matches_teams_times_rounds():
    runs = generate_schedule(**_base_kwargs())
    # 4 teams, 4 rounds, no byes (columns evenly divide) -> 16 runs.
    assert len(runs) == 16


def test_generate_schedule_is_deterministic_with_fixed_rng_seed():
    runs_a = generate_schedule(**_base_kwargs(rng=random.Random(7)))
    runs_b = generate_schedule(**_base_kwargs(rng=random.Random(7)))
    assert [r.team_name for r in runs_a] == [r.team_name for r in runs_b]


@pytest.mark.parametrize(
    "start",
    [
        # Spring forward: wall-clock stepping repeated 01:00 UTC.
        datetime(2027, 3, 28, 1, 30, tzinfo=ZoneInfo("Europe/Berlin")),
        # Fall back: wall-clock stepping skipped the repeated hour.
        datetime(2026, 10, 25, 2, 0, tzinfo=ZoneInfo("Europe/Berlin")),
    ],
)
def test_generate_schedule_keeps_slot_length_across_dst_change(start):
    runs = generate_schedule(
        **_base_kwargs(
            teams=[f"T{i}" for i in range(8)],
            rounds=["R1"],
            fields=["F1"],
            maps=["M1"],
            days=1,
            slot_minutes=30,
            start_time=start,
        )
    )
    instants = sorted(r.start_time.astimezone(UTC) for r in runs)
    gaps = {(b - a).total_seconds() / 60 for a, b in pairwise(instants)}
    assert gaps == {30}


@pytest.mark.parametrize(
    ("first_day_start", "expected_day_two"),
    [
        # 01:30 + 1h lands on 02:30, which Berlin skips: move to 03:30.
        ((1, 30), (3, 30)),
        # 02:30 + 1h is 03:30, a real time: keep it.
        ((2, 30), (3, 30)),
    ],
)
def test_generate_schedule_next_day_start_is_a_real_local_time_across_dst_gap(
    first_day_start, expected_day_two
):
    """Day two starts one hour after day one's clock time. On the
    spring-forward day that target can be skipped; the preview
    (``isoformat``) and the stored instant must agree on the local time."""
    berlin = ZoneInfo("Europe/Berlin")
    runs = generate_schedule(
        **_base_kwargs(
            teams=["A"],
            rounds=["R1", "R2"],
            fields=["F1"],
            maps=["M1", "M2"],
            days=2,
            start_time=datetime(2027, 3, 27, *first_day_start, tzinfo=berlin),
        )
    )
    day_two = next(r.start_time for r in runs if r.round_name == "R2")
    stored = datetime.fromisoformat(day_two.isoformat()).astimezone(berlin)
    assert stored.replace(tzinfo=None) == day_two.replace(tzinfo=None)
    assert (stored.hour, stored.minute) == expected_day_two
