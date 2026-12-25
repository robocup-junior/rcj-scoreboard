"""Unit tests for rescue.schedule_generator (pure, no DB)."""

import random
from datetime import UTC, datetime, time, timedelta
from itertools import pairwise, product
from zoneinfo import ZoneInfo

import pytest

from rescue.schedule_generator import (
    SCHEDULE_MODE_FIXED_MAP,
    SCHEDULE_MODE_SCRAMBLED,
    fields_change_maps,
    generate_schedule,
)


@pytest.mark.sweep
@pytest.mark.parametrize(("n_rounds", "n_fields"), [(3, 4), (5, 2), (4, 3)])
def test_rounds_need_not_divide_by_fields_and_every_field_is_used(n_rounds, n_fields):
    teams = [f"T{i}" for i in range(8)]
    runs = generate_schedule(
        **_base_kwargs(
            teams=teams,
            rounds=[f"R{i}" for i in range(n_rounds)],
            fields=[f"F{i}" for i in range(n_fields)],
            maps=[f"M{i}" for i in range(n_rounds)],
            slot_minutes=[12] * n_rounds,
        )
    )
    assert {r.field for r in runs} == {f"F{i}" for i in range(n_fields)}


def _one_lane(**overrides):
    return generate_schedule(
        **{
            **dict(teams=["A"], fields=["F1"], maps=[], rng=random.Random(0)),
            **overrides,
        }
    )


@pytest.mark.sweep
def test_the_break_follows_every_round_of_a_day():
    runs = _one_lane(
        teams=["A", "B"],
        fields=["F1", "F2"],
        rounds=["R1", "R2", "R3"],
        slot_minutes=[10] * 3,
        break_minutes=15,
        start_time=datetime(2026, 7, 17, 9, 0),
    )
    starts = sorted({(r.start.day, r.start.hour, r.start.minute) for r in runs})
    assert starts == [(17, 9, 0), (17, 9, 25), (17, 9, 50)]


def _round_two(slot, **overrides):
    runs = _one_lane(
        rounds=["R1", "R2"],
        slot_minutes=[slot, 10],
        break_minutes=15,
        start_time=datetime(2026, 7, 17, 9, 0),
        **overrides,
    )
    return runs[1].start.time()


@pytest.mark.sweep
def test_the_next_round_starts_after_the_break_rounded_up_to_five_minutes():
    assert _round_two(108) == time(11, 5)  # R1 ends 10:48, + 15 = 11:03
    assert _round_two(105) == time(11, 0)  # R1 ends 10:45, + 15 = 11:00 stays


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


@pytest.mark.sweep
def test_generate_schedule_fixed_map_uses_one_map_per_round_for_every_field():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_FIXED_MAP))
    by_round_map = {}
    for run in runs:
        by_round_map.setdefault(run.round, set()).add(run.map)
    for round_name, maps_used in by_round_map.items():
        assert len(maps_used) == 1, (round_name, maps_used)


@pytest.mark.sweep
def test_generate_schedule_field_slots_share_start_time_within_a_round():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_SCRAMBLED))
    by_round = {}
    for run in runs:
        by_round.setdefault(run.round, []).append(run)
    for round_runs in by_round.values():
        # 2 fields, 4 teams -> 2 teams per field slot; within one round the
        # two fields' first slot share a start time.
        first_slot_times = {r.start for r in round_runs[:2]}
        assert len(first_slot_times) == 1


@pytest.mark.sweep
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
            slot_minutes=[30],
            start_time=start,
        )
    )
    instants = sorted(r.start.astimezone(UTC) for r in runs)
    gaps = {(b - a).total_seconds() / 60 for a, b in pairwise(instants)}
    assert gaps == {30}


@pytest.mark.sweep
def test_a_round_the_calendar_pushes_into_the_next_morning_skips_no_day():
    day_one = datetime(2026, 7, 17, 9, tzinfo=UTC)
    day_two = datetime(2026, 7, 18, 9, 30, tzinfo=UTC)
    runs = generate_schedule(
        teams=["A", "B"],
        rounds=["R1", "R2"],
        fields=["F1"],
        maps=[],
        slot_minutes=[12, 12],
        break_minutes=15,
        start_time=day_one,
        rng=random.Random(0),
        # Day one is taken: the calendar pushes R1 into day two's morning.
        fit=lambda start, length, pairs: max(start, day_two),
    )
    assert {r.start.date() for r in runs} == {day_two.date()}
    # R1 runs 09:30-09:54; R2 follows after the 15-minute break, on the next 5 minutes.
    assert min(r.start for r in runs if r.round == "R2") == datetime(
        2026, 7, 18, 10, 10, tzinfo=UTC
    )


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
        r.round: r.start
        for r in runs
        if r.start == min(x.start for x in runs if x.round == r.round)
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
    assert {r.map for r in runs if r.round == "R3"} == {"M3", "M1"}


@pytest.mark.sweep
def test_the_same_maps_on_a_field_need_only_the_break():
    runs = generate_schedule(
        **_base_kwargs(rounds=["R1", "R2", "R3", "R4"], map_change_minutes=30, break_minutes=10)
    )  # 4 maps on 2 fields: R1 and R2 play the same two maps, then R3 and R4 the other two
    starts = _round_starts(runs)
    assert starts["R2"] == datetime(2026, 7, 17, 9, 35)  # R1 ends 9:24 + the break
    assert starts["R3"] == datetime(2026, 7, 17, 10, 30)  # R2 ends 9:59 + 30
    assert starts["R4"] == datetime(2026, 7, 17, 11, 5)  # R3 ends 10:54 + the break


@pytest.mark.sweep
@pytest.mark.parametrize("overrides", [{}, {"map_change_minutes": 5}], ids=["none", "shorter"])
def test_a_map_change_time_not_longer_than_the_break_changes_nothing(overrides):
    # Only the 10-minute break applies: R1 9:00-9:24, R2 9:35-9:59, R3 10:10.
    assert _round_starts(_three_maps(**overrides)) == {
        "R1": datetime(2026, 7, 17, 9, 0),
        "R2": datetime(2026, 7, 17, 9, 35),
        "R3": datetime(2026, 7, 17, 10, 10),
    }


@pytest.mark.sweep
def test_an_avoid_item_during_the_map_change_wins_without_stacking():
    avoid = (datetime(2026, 7, 17, 10, 30), datetime(2026, 7, 17, 11, 20))

    def fit(start, length, pairs):
        return avoid[1] if start < avoid[1] and avoid[0] < start + length else start

    starts = _round_starts(_three_maps(map_change_minutes=30, fit=fit))
    # R2 ends 10:19, so R3 would start 10:50, inside the Avoid item: at its end, not + 30.
    assert starts["R3"] == datetime(2026, 7, 17, 11, 20)


def _four_fields(n_teams, mode):
    return generate_schedule(
        **_base_kwargs(
            teams=[f"T{i}" for i in range(n_teams)],
            fields=[f"F{i}" for i in range(4)],
            schedule_mode=mode,
        )
    )


@pytest.mark.sweep
@pytest.mark.parametrize("mode", [SCHEDULE_MODE_SCRAMBLED, SCHEDULE_MODE_FIXED_MAP])
@pytest.mark.parametrize("n_teams", [8, 10])
def test_a_team_keeps_its_slot_in_every_round(n_teams, mode):
    runs = _four_fields(n_teams, mode)
    slots = {}  # team -> its slot (the rank of its start within the round) per round
    for round_name in ("R1", "R2", "R3", "R4"):
        times = sorted({r.start for r in runs if r.round == round_name})
        for r in runs:
            if r.round == round_name:
                slots.setdefault(r.team, []).append(times.index(r.start))
    assert len(slots) == n_teams
    assert all(len(set(per_round)) == 1 for per_round in slots.values()), slots


@pytest.mark.sweep
@pytest.mark.parametrize("n_teams", [8, 10])
def test_every_team_plays_every_field_and_map_once_and_a_field_keeps_its_map(n_teams):
    runs = _four_fields(n_teams, SCHEDULE_MODE_SCRAMBLED)
    for team in {r.team for r in runs}:
        mine = [r for r in runs if r.team == team]
        assert sorted(r.map for r in mine) == ["M1", "M2", "M3", "M4"]
        assert sorted(r.field for r in mine) == ["F0", "F1", "F2", "F3"]
        assert len({r.start for r in mine}) == 4  # never two runs at once
    assert len({(r.field, r.map) for r in runs}) == 4  # one map per field


@pytest.mark.sweep
@pytest.mark.parametrize("map_change_minutes", [0, 30])
@pytest.mark.parametrize(("n_fields", "n_maps"), [(2, 3), (3, 4), (3, 5), (4, 5)])
@pytest.mark.parametrize("n_teams", [6, 8, 10])
def test_with_fewer_fields_than_maps_every_team_plays_every_map_once(
    n_teams, n_fields, n_maps, map_change_minutes
):
    maps = [f"M{i}" for i in range(n_maps)]
    runs = generate_schedule(
        **_base_kwargs(
            teams=[f"T{i}" for i in range(n_teams)],
            rounds=[f"R{i}" for i in range(n_maps)],
            fields=[f"F{i}" for i in range(n_fields)],
            maps=maps,
            slot_minutes=[12] * n_maps,
            map_change_minutes=map_change_minutes,
        )
    )
    for team in {r.team for r in runs}:
        mine = [r for r in runs if r.team == team]
        per_field = [sum(r.field == f"F{i}" for r in mine) for i in range(n_fields)]
        assert max(per_field) - min(per_field) <= 1  # the fields as evenly as possible
    for round_name in {r.round for r in runs}:
        hosted = {(r.field, r.map) for r in runs if r.round == round_name}
        assert len({f for f, _ in hosted}) == len(hosted)  # a field hosts one map a round
        assert len({m for _, m in hosted}) == len(hosted)  # no map on two fields at once
    assert {(r.map, r.group) for r in runs} == {(m, i) for i, m in enumerate(maps, 1)}


# The map change time only matters where a field changes its map between rounds.
@pytest.mark.sweep
@pytest.mark.parametrize(
    ("n_fields", "n_maps", "n_teams", "map_change_minutes"),
    [
        (f, m, t, mc)
        for f, m, t in product(range(1, 6), range(1, 6), range(3, 13))
        for mc in (0, 60)
        if mc == 0 or fields_change_maps(f, m)
    ],
)
def test_scrambled_every_team_plays_every_map_once_whatever_the_field_and_map_counts(
    n_fields, n_maps, n_teams, map_change_minutes
):
    maps = [f"M{i}" for i in range(n_maps)]
    runs = generate_schedule(
        **_base_kwargs(
            teams=[f"T{i}" for i in range(n_teams)],
            rounds=[f"R{i}" for i in range(n_maps)],
            fields=[f"F{i}" for i in range(n_fields)],
            maps=maps,
            slot_minutes=[12] * n_maps,
            map_change_minutes=map_change_minutes,
            schedule_mode=SCHEDULE_MODE_SCRAMBLED,
        )
    )
    assert len(runs) == n_teams * n_maps  # each team once per round
    for team in {r.team for r in runs}:
        mine = [r for r in runs if r.team == team]
        assert sorted(r.map for r in mine) == maps, (team, [r.map for r in mine])
        assert len({r.round for r in mine}) == n_maps
        assert len({r.start for r in mine}) == n_maps  # never two runs at once
    assert len({(r.field, r.start) for r in runs}) == len(runs)  # no field twice
    slots = {}
    for round_name in {r.round for r in runs}:
        times = sorted({r.start for r in runs if r.round == round_name})
        for r in runs:
            if r.round == round_name:
                slots.setdefault(r.team, set()).add(times.index(r.start))
    assert all(len(per_round) == 1 for per_round in slots.values())  # the same running order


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
        hosted.setdefault(r.field, {})[r.round] = r.map
    changes = any(len(set(per_round.values())) > 1 for per_round in hosted.values())
    assert changes == fields_change_maps(n_fields, n_maps, mode)
    assert not fields_change_maps(0, n_maps, mode) and not fields_change_maps(n_fields, 0, mode)


@pytest.mark.sweep
@pytest.mark.parametrize("n_fields", [1, 2, 3])
def test_a_simulation_stage_never_asks_for_a_map_change_and_keeps_every_round_on_the_day(
    n_fields,
):
    runs = generate_schedule(
        teams=[f"T{i}" for i in range(6)],
        rounds=["R1", "R2", "R3"],
        fields=[f"F{i}" for i in range(n_fields)],
        maps=[],
        slot_minutes=[20, 20, 20],
        break_minutes=10,
        map_change_minutes=45,  # nothing changes map: the 45 is never used
        start_time=datetime(2026, 7, 17, 9, 0),
        rng=random.Random(1),
    )
    assert {r.start.date() for r in runs} == {datetime(2026, 7, 17).date()}
    starts = _round_starts(runs)
    round_and_break = -(-6 // n_fields) * 20 + 10
    assert starts["R2"] - starts["R1"] == timedelta(minutes=round_and_break + -round_and_break % 5)
    assert {r.map for r in runs} == {None}


@pytest.mark.sweep
def test_fixed_map_changes_the_map_every_round_after_the_map_change_time():
    runs = generate_schedule(
        **_base_kwargs(
            rounds=["R1", "R2"],
            maps=["M1", "M2"],
            slot_minutes=[12, 12],
            break_minutes=10,
            map_change_minutes=40,
            schedule_mode=SCHEDULE_MODE_FIXED_MAP,
        )
    )
    starts = _round_starts(runs)
    assert starts["R2"] - starts["R1"] == timedelta(
        minutes=65
    )  # a round (24), then the change (40), up to 5 minutes
