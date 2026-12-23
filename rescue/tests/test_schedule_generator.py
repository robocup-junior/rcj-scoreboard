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
    assert {r.field_name for r in runs} == {f"F{i}" for i in range(n_fields)}
    for team in teams:
        assert sorted(r.round_name for r in runs if r.team_name == team) == sorted(
            f"R{i}" for i in range(n_rounds)
        )
    starts = [(r.team_name, r.start_time) for r in runs]
    assert len(starts) == len(set(starts))


def test_validate_needs_one_run_length_per_round():
    with pytest.raises(ValueError, match="one run length per round"):
        validate_schedule_inputs(
            teams=["A"],
            rounds=["R1", "R2"],
            fields=["F1"],
            maps=["M1", "M2"],
            slot_minutes=[10],
        )


@pytest.mark.sweep
def test_each_round_advances_by_its_own_minutes():
    runs = generate_schedule(
        **_base_kwargs(
            teams=["A", "B"],
            rounds=["R1", "R2"],
            fields=["F1", "F2"],
            maps=["M1", "M2"],
            slot_minutes=[10, 20],
            break_minutes=20,
        )
    )
    # R1 at 9:00 (10 min), a 20-minute break, R2 at 9:30.
    assert sorted({r.start_time.minute for r in runs}) == [0, 30]


def _one_lane(**overrides):
    return generate_schedule(
        **{
            **dict(teams=["A"], fields=["F1"], maps=[], require_maps=False, rng=random.Random(0)),
            **overrides,
        }
    )


@pytest.mark.sweep
def test_the_break_follows_every_round_of_a_day():
    runs = _one_lane(
        rounds=["R1", "R2", "R3"],
        slot_minutes=[10] * 3,
        break_minutes=15,
        start_time=datetime(2026, 7, 17, 9, 0),
    )
    assert [(r.start_time.hour, r.start_time.minute) for r in runs] == [(9, 0), (9, 25), (9, 50)]


@pytest.mark.sweep
def test_a_simulation_stage_plays_its_rounds_on_one_day_with_the_break_between_them():
    """A stage without maps (Simulation): one field, three rounds, as production lays them out."""
    runs = _one_lane(
        rounds=["R1", "R2", "R3"],
        slot_minutes=[60, 60, 60],
        break_minutes=30,
        start_time=datetime(2026, 7, 17, 9, 0),
    )
    assert [r.start_time for r in runs] == [
        datetime(2026, 7, 17, 9, 0),
        datetime(2026, 7, 17, 10, 30),
        datetime(2026, 7, 17, 12, 0),
    ]


def _round_two(slot, **overrides):
    runs = _one_lane(
        rounds=["R1", "R2"],
        slot_minutes=[slot, 10],
        break_minutes=15,
        start_time=datetime(2026, 7, 17, 9, 0),
        **overrides,
    )
    return runs[1].start_time.time()


@pytest.mark.sweep
def test_the_next_round_starts_after_the_break_rounded_up_to_five_minutes():
    assert _round_two(108) == time(11, 5)  # R1 ends 10:48, + 15 = 11:03
    assert _round_two(105) == time(11, 0)  # R1 ends 10:45, + 15 = 11:00 stays


@pytest.mark.sweep
def test_runs_of_a_round_are_back_to_back():
    runs = _one_lane(
        teams=["A", "B", "C"],
        rounds=["R1"],
        slot_minutes=[12],
        break_minutes=15,
        start_time=datetime(2026, 7, 17, 9, 0),
    )
    assert [r.start_time.time() for r in runs] == [time(9, 0), time(9, 12), time(9, 24)]


@pytest.mark.sweep
def test_an_avoid_item_after_the_round_wins_over_the_break_without_stacking():
    avoid = (datetime(2026, 7, 17, 12, 5), datetime(2026, 7, 17, 13, 0))

    def fit(start, length, pairs):  # as calendar_fit: past an Avoid item the slot overlaps
        return avoid[1] if start < avoid[1] and avoid[0] < start + length else start

    # R1 ends 12:00; 12:15 falls inside the Avoid item, so R2 starts at its end.
    assert _round_two(180, fit=fit) == time(13, 0)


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
def test_generate_schedule_every_team_plays_every_map_once_scrambled():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_SCRAMBLED))
    by_team = {}
    for run in runs:
        by_team.setdefault(run.team_name, set()).add(run.map_name)
    for team in ["A", "B", "C", "D"]:
        assert by_team[team] == {"M1", "M2", "M3", "M4"}, by_team[team]


@pytest.mark.sweep
def test_generate_schedule_fixed_map_uses_one_map_per_round_for_every_field():
    runs = generate_schedule(**_base_kwargs(schedule_mode=SCHEDULE_MODE_FIXED_MAP))
    by_round_map = {}
    for run in runs:
        by_round_map.setdefault(run.round_name, set()).add(run.map_name)
    for round_name, maps_used in by_round_map.items():
        assert len(maps_used) == 1, (round_name, maps_used)


@pytest.mark.sweep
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
    instants = sorted(r.start_time.astimezone(UTC) for r in runs)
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
        break_minutes=0,
        start_time=day_one,
        require_maps=False,
        rng=random.Random(0),
        # Day one is taken: the calendar pushes R1 into day two's morning.
        fit=lambda start, length, pairs: max(start, day_two),
    )
    assert {r.start_time.date() for r in runs} == {day_two.date()}
    # R1 runs 09:30-09:54; R2 follows at once, on the next 5 minutes.
    assert min(r.start_time for r in runs if r.round_name == "R2") == datetime(
        2026, 7, 18, 9, 55, tzinfo=UTC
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
        r.round_name: r.start_time
        for r in runs
        if r.start_time == min(x.start_time for x in runs if x.round_name == r.round_name)
    }


@pytest.mark.sweep
def test_without_a_map_change_time_a_field_changes_its_map_after_the_break_alone():
    # 2 fields, 3 maps: the maps move between rounds. Empty = 0 minutes: only the break (10) applies,
    # R1 9:00-9:24, R2 9:35-9:59, R3 10:10; every round on the same day.
    assert _round_starts(_three_maps()) == {
        "R1": datetime(2026, 7, 17, 9, 0),
        "R2": datetime(2026, 7, 17, 9, 35),
        "R3": datetime(2026, 7, 17, 10, 10),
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
def test_a_map_change_time_shorter_than_the_break_changes_nothing():
    starts = _round_starts(_three_maps(map_change_minutes=5))
    assert starts["R3"] == datetime(2026, 7, 17, 10, 10)  # R2 ends 9:59 + the 10-minute break


def _r3_with_fields_closing_at(hour, minute):
    closes = datetime(2026, 7, 17, hour, minute)
    morning = datetime(2026, 7, 18, 9, 0)

    def fit(start, length, pairs):  # the fields close at ``closes`` and open at 9:00 again
        return morning if start + length > closes and start < morning else start

    return _round_starts(_three_maps(map_change_minutes=30, fit=fit))["R3"]


@pytest.mark.sweep
def test_a_round_past_the_end_of_the_day_moves_to_the_next_morning():
    # R3 would start at 10:50 (its first runs end 11:02).
    assert _r3_with_fields_closing_at(11, 2) == datetime(2026, 7, 17, 10, 50)
    assert _r3_with_fields_closing_at(11, 1) == datetime(2026, 7, 18, 9, 0)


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
        times = sorted({r.start_time for r in runs if r.round_name == round_name})
        for r in runs:
            if r.round_name == round_name:
                slots.setdefault(r.team_name, []).append(times.index(r.start_time))
    assert len(slots) == n_teams
    assert all(len(set(per_round)) == 1 for per_round in slots.values()), slots


@pytest.mark.sweep
@pytest.mark.parametrize("n_teams", [8, 10])
def test_every_team_plays_every_field_and_map_once_and_a_field_keeps_its_map(n_teams):
    runs = _four_fields(n_teams, SCHEDULE_MODE_SCRAMBLED)
    for team in {r.team_name for r in runs}:
        mine = [r for r in runs if r.team_name == team]
        assert sorted(r.map_name for r in mine) == ["M1", "M2", "M3", "M4"]
        assert sorted(r.field_name for r in mine) == ["F0", "F1", "F2", "F3"]
        assert len({r.start_time for r in mine}) == 4  # never two runs at once
    assert len({(r.field_name, r.map_name) for r in runs}) == 4  # one map per field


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
    assert len(runs) == n_teams * n_maps
    for team in {r.team_name for r in runs}:
        mine = [r for r in runs if r.team_name == team]
        assert sorted(r.map_name for r in mine) == maps
        assert len({r.start_time for r in mine}) == n_maps  # never two runs at once
        per_field = [sum(r.field_name == f"F{i}" for r in mine) for i in range(n_fields)]
        assert max(per_field) - min(per_field) <= 1  # the fields as evenly as possible
    assert len({(r.field_name, r.start_time) for r in runs}) == len(runs)
    for round_name in {r.round_name for r in runs}:
        hosted = {(r.field_name, r.map_name) for r in runs if r.round_name == round_name}
        assert len({f for f, _ in hosted}) == len(hosted)  # a field hosts one map a round
        assert len({m for _, m in hosted}) == len(hosted)  # no map on two fields at once


@pytest.mark.sweep
@pytest.mark.parametrize("n_teams", [6, 8, 10])
def test_with_fewer_fields_than_maps_a_team_keeps_its_slot_and_the_group_is_the_map(n_teams):
    runs = generate_schedule(
        **_base_kwargs(
            teams=[f"T{i}" for i in range(n_teams)],
            rounds=["R1", "R2", "R3"],
            fields=["F1", "F2"],
            maps=["M1", "M2", "M3"],
            slot_minutes=[12] * 3,
        )
    )
    slots = {}
    for round_name in ("R1", "R2", "R3"):
        times = sorted({r.start_time for r in runs if r.round_name == round_name})
        for r in runs:
            if r.round_name == round_name:
                slots.setdefault(r.team_name, []).append(times.index(r.start_time))
    assert all(len(set(per_round)) == 1 for per_round in slots.values()), slots
    assert {(r.map_name, r.normalization_group) for r in runs} == {
        ("M1", 1),
        ("M2", 2),
        ("M3", 3),
    }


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
        )
    )
    assert len(runs) == n_teams * n_maps  # each team once per round
    for team in {r.team_name for r in runs}:
        mine = [r for r in runs if r.team_name == team]
        assert sorted(r.map_name for r in mine) == maps, (team, [r.map_name for r in mine])
        assert len({r.round_name for r in mine}) == n_maps
        assert len({r.start_time for r in mine}) == n_maps  # never two runs at once
    assert len({(r.field_name, r.start_time) for r in runs}) == len(runs)  # no field twice
    slots = {}
    for round_name in {r.round_name for r in runs}:
        times = sorted({r.start_time for r in runs if r.round_name == round_name})
        for r in runs:
            if r.round_name == round_name:
                slots.setdefault(r.team_name, set()).add(times.index(r.start_time))
    assert all(len(per_round) == 1 for per_round in slots.values())  # the same running order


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


@pytest.mark.sweep
def test_the_round_after_one_the_calendar_pushed_follows_after_the_break():
    """R1 (two hours) does not fit on day one: the calendar pushes it to 09:30 on the 18th, and R2
    follows its end by the break, not at some imposed morning time."""

    def fit(start, length, pairs):
        pushed = datetime(2026, 7, 18, 9, 30)
        return pushed if start < pushed and length == timedelta(minutes=120) else start

    runs = _one_lane(
        rounds=["R1", "R2"],
        slot_minutes=[120, 10],
        break_minutes=15,
        start_time=datetime(2026, 7, 17, 9, 0),
        fit=fit,
    )
    assert [r.start_time for r in runs] == [
        datetime(2026, 7, 18, 9, 30),
        datetime(2026, 7, 18, 11, 45),
    ]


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
        require_maps=False,
        slot_minutes=[20, 20, 20],
        break_minutes=10,
        map_change_minutes=45,  # nothing changes map: the 45 is never used
        start_time=datetime(2026, 7, 17, 9, 0),
        rng=random.Random(1),
    )
    assert {r.start_time.date() for r in runs} == {datetime(2026, 7, 17).date()}
    starts = _round_starts(runs)
    round_and_break = -(-6 // n_fields) * 20 + 10
    assert starts["R2"] - starts["R1"] == timedelta(minutes=round_and_break + -round_and_break % 5)
    assert {r.map_name for r in runs} == {""}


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
