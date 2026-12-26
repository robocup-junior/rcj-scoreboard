"""Unit tests for rescue.schedule_generator (pure, no DB)."""

import random
from datetime import datetime
from itertools import product

import pytest

from rescue.schedule_generator import (
    SCHEDULE_MODE_FIXED_MAP,
    SCHEDULE_MODE_SCRAMBLED,
    fields_change_maps,
    generate_schedule,
    validate_schedule_inputs,
)


def test_validate_requires_teams_rounds_fields():
    with pytest.raises(ValueError, match="at least one team"):
        validate_schedule_inputs(teams=[], rounds=["R1"], fields=["F1"], maps=["M1"])


def test_validate_requires_maps():
    with pytest.raises(ValueError, match="at least one map"):
        validate_schedule_inputs(teams=["A"], rounds=["R1"], fields=["F1"], maps=[])


def test_validate_rounds_must_match_maps_count():
    with pytest.raises(ValueError, match="rounds must match"):
        validate_schedule_inputs(teams=["A"], rounds=["R1", "R2"], fields=["F1"], maps=["M1"])


def test_validate_needs_one_run_length_per_round():
    with pytest.raises(ValueError, match="one run length per round"):
        validate_schedule_inputs(
            teams=["A"],
            rounds=["R1", "R2"],
            fields=["F1"],
            maps=["M1", "M2"],
            slot_minutes=[10],
        )


def _base_kwargs(**overrides):
    kwargs = dict(
        teams=["A", "B", "C", "D"],
        rounds=["R1", "R2", "R3", "R4"],
        fields=["F1", "F2"],
        maps=["M1", "M2", "M3", "M4"],
        slot_minutes=[12] * 4,
        break_minutes=36,
        start_time=datetime(2026, 7, 17, 9, 0),
        rng=random.Random(42),
    )
    kwargs.update(overrides)
    return kwargs


def _three_maps(**overrides):
    """3 rounds of 12 minutes (2 teams per field: a round lasts 24), 2 fields, 3 maps."""
    return generate_schedule(
        **_base_kwargs(
            rounds=["R1", "R2", "R3"],
            maps=["M1", "M2", "M3"],
            slot_minutes=[12] * 3,
            break_minutes=10,
            **overrides,
        )
    )


def _round_starts(runs):
    return {
        r.round_name: r.start_time
        for r in runs
        if r.start_time == min(x.start_time for x in runs if x.round_name == r.round_name)
    }


def test_a_map_change_time_keeps_the_rounds_on_one_day_with_the_gap_where_a_map_changes():
    runs = _three_maps(map_change_minutes=30)
    # 3 maps on 2 fields: the maps move between rounds, so each round follows the last after the
    # 30 minutes: R1 9:00-9:24, R2 9:54 (up to 9:55) to 10:19, R3 10:49 (up to 10:50).
    assert _round_starts(runs) == {
        "R1": datetime(2026, 7, 17, 9, 0),
        "R2": datetime(2026, 7, 17, 9, 55),
        "R3": datetime(2026, 7, 17, 10, 50),
    }
    assert {r.map_name for r in runs if r.round_name == "R3"} == {"M3", "M1"}


# The map change time only matters where a field changes its map between rounds.


def test_the_map_change_time_is_asked_when_a_field_changes_its_map():
    assert not fields_change_maps(4, 4) and not fields_change_maps(4, 2)
    assert fields_change_maps(2, 4) and fields_change_maps(2, 3) and fields_change_maps(4, 3)
    assert (
        fields_change_maps(3, 2) and not fields_change_maps(0, 3) and not fields_change_maps(3, 0)
    )
    # Fixed map changes the map every round, however many fields.
    assert fields_change_maps(4, 4, SCHEDULE_MODE_FIXED_MAP)
    assert fields_change_maps(2, 2, SCHEDULE_MODE_FIXED_MAP)
    assert not fields_change_maps(2, 1, SCHEDULE_MODE_FIXED_MAP)


@pytest.mark.parametrize("mode", [SCHEDULE_MODE_SCRAMBLED, SCHEDULE_MODE_FIXED_MAP])
@pytest.mark.parametrize(("n_fields", "n_maps"), list(product(range(1, 6), range(1, 6))))
def test_the_map_change_time_is_asked_exactly_when_a_field_changes_its_map(n_fields, n_maps, mode):
    runs = generate_schedule(
        **_base_kwargs(
            teams=[f"T{i}" for i in range(8)],
            rounds=[f"R{i}" for i in range(n_maps)],
            fields=[f"F{i}" for i in range(n_fields)],
            maps=[f"M{i}" for i in range(n_maps)],
            slot_minutes=[12] * n_maps,
            schedule_mode=mode,
        )
    )
    hosted = {}
    for r in runs:
        hosted.setdefault(r.field_name, {})[r.round_name] = r.map_name
    changes = any(len(set(per_round.values())) > 1 for per_round in hosted.values())
    assert changes == fields_change_maps(n_fields, n_maps, mode)
