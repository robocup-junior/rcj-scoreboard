"""Event blocks in auto-place, the slot grid and the manual editor (#388 B3)."""

import datetime

import pytest

from core.tests.factories import LeagueFactory, StageFactory, make_event_block
from soccer.models import Match
from soccer.schedule.autoplace import autoplace_stage
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError
from soccer.schedule.grid import Block, Grid
from soccer.schedule.problems import BLOCKED_PERIOD
from soccer.tests.audit_helpers import log_entries
from soccer.tests.schedule_changes_helpers import change_schedule
from soccer.tests.scheduling_helpers import (
    at,
    open_field,
    pending_match,
    scheduled_match,
    with_referees,
)
from tests.facets import scenario
from tests.helpers import change

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

T = datetime.time
MIN = datetime.timedelta(minutes=1)
UTC = datetime.UTC


def _dt(hour, minute=0):
    return datetime.datetime(2026, 11, 28, hour, minute, tzinfo=UTC)


def block(tournament, start, end, **kwargs):
    defaults = {"name": "Ceremony", "kind": "blocked", "grid_after": "restart"}
    if kwargs.get("kind", "blocked") != "blocked":
        defaults["grid_after"] = ""
    defaults.update(date=tournament.start_date, starts_at=start, ends_at=end)
    return make_event_block(tournament=tournament, **{**defaults, **kwargs})


def starts(*matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


def place(stage, n):
    matches = [pending_match(stage, duration=None) for _ in range(n)]
    autoplace_stage(with_referees(stage, 0))
    return matches


# --- the grid around a block ---------------------------------------------------------


def _grid(grid_after, custom=None):
    ceremony = Block("Ceremony", None, _dt(10), _dt(10, 30), grid_after, custom and _dt(*custom))
    return Grid(_dt(9), 40 * MIN, (ceremony,))


def facet_grid_after_a_block():
    for grid_after, custom, first_after_block, then in [
        ("restart", None, _dt(10, 30), _dt(11, 10)),
        ("keep", None, _dt(11, 0), _dt(11, 40)),
        ("custom", (10, 45), _dt(10, 45), _dt(11, 25)),
    ]:
        grid = _grid(grid_after, custom)
        assert grid.snap_up(_dt(9, 1)) == _dt(9, 40)  # before the block nothing changes
        assert grid.snap_up(_dt(10, 30)) == first_after_block
        assert grid.snap_up(first_after_block + MIN) == then
    # A custom start between the block's end and the first grid point.
    assert _grid("custom", (10, 45)).snap_up(_dt(10, 31)) == _dt(10, 45)


# --- auto-place ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "grid_after, custom, expected",
    [
        ("keep", None, [(9, 0), (9, 40), (11, 0), (11, 40), (12, 20)]),
        ("restart", None, [(9, 0), (9, 40), (10, 50), (11, 30), (12, 10)]),
        ("custom", (11, 15), [(9, 0), (9, 40), (11, 15), (11, 55), (12, 35)]),
    ],
)
def facet_restart_keep_and_custom_give_the_expected_grid(
    tournament, league, stage, grid_after, custom, expected
):
    open_field(tournament, end=T(13, 30))
    block(
        tournament,
        T(10, 20),
        T(10, 50),
        grid_after=grid_after,
        custom_start=T(*custom) if custom else None,
    )
    matches = place(stage, 5)
    assert starts(*matches) == [at(tournament, *hm) for hm in expected]


def facet_auto_place_never_overlaps_a_blocked_period(tournament, league, stage):
    open_field(tournament, end=T(16))
    open_field(tournament, end=T(16))
    block(tournament, T(9, 30), T(10, 15))
    block(tournament, T(11, 0), T(11, 20), name="Photo", grid_after="keep")
    matches = place(stage, 6)
    blocked = [
        (at(tournament, 9, 30), at(tournament, 10, 15)),
        (at(tournament, 11), at(tournament, 11, 20)),
    ]
    for start in starts(*matches):
        assert start is not None
        end = start + datetime.timedelta(minutes=40)
        assert all(end <= b_start or start >= b_end for b_start, b_end in blocked), start


def facet_global_blocks_apply_to_every_league_and_league_blocks_only_to_theirs(
    tournament, league, stage
):
    other_stage = StageFactory(league=LeagueFactory(tournament=tournament))
    open_field(tournament)
    block(tournament, T(9), T(9, 45), name="Mine only", league=league)

    (mine,) = place(stage, 1)
    (theirs,) = place(other_stage, 1)

    assert starts(mine) == [at(tournament, 9, 45)]
    assert starts(theirs) == [at(tournament, 9)]  # the block is not theirs


def facet_a_global_block_applies_to_every_league(tournament, league, stage):
    other_stage = StageFactory(league=LeagueFactory(tournament=tournament))
    open_field(tournament)
    open_field(tournament)
    block(tournament, T(9), T(9, 45))
    (first,) = place(stage, 1)
    (second,) = place(other_stage, 1)
    assert starts(first) == [at(tournament, 9, 45)]
    assert starts(second) == [at(tournament, 9, 45)]  # second table, same restart


def facet_an_info_block_does_not_stop_placement(tournament, league, stage):
    open_field(tournament)
    block(tournament, T(9), T(10), kind="info")
    (match,) = place(stage, 1)
    assert starts(match) == [at(tournament, 9)]


def facet_a_lunch_block_does_not_move_a_match_that_cannot_avoid_it(tournament, league, stage):
    open_field(tournament, start=T(9), end=T(9, 40))
    block(tournament, T(9), T(9, 40), kind="lunch")
    (match,) = place(stage, 1)
    assert starts(match) == [at(tournament, 9)]


def facet_changing_grid_after_later_moves_nothing(tournament, league, stage):
    open_field(tournament, end=T(13, 30))
    ceremony = block(tournament, T(10, 20), T(10, 50))
    matches = place(stage, 4)
    before = starts(*matches)
    versions = [Match.objects.get(pk=m.pk).version for m in matches]
    change(ceremony, grid_after="keep")
    assert starts(*matches) == before
    assert [Match.objects.get(pk=m.pk).version for m in matches] == versions


# --- the manual editor warns and lets the host confirm -------------------------------


def _move(match, field, hour, minute=0):
    return ScheduleChange(
        match, match.version, at(match.stage.league.tournament, hour, minute), field
    )


def facet_restaffing_a_match_already_in_a_blocked_period_needs_no_confirmation(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 9, 30))
    block(tournament, T(9), T(9, 45))  # the match was placed there before the block existed

    change_schedule([_move(match, field, 9, 30)])  # same start, same length

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)


def facet_a_changed_slot_length_in_a_blocked_period_still_asks(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 9, 30))
    block(tournament, T(9), T(9, 45))
    change = ScheduleChange(match, match.version, at(tournament, 9, 30), field, None, 20 * MIN)

    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([change])

    assert error.value.needs_confirm and "Ceremony" in error.value.errors[0]


def facet_confirmed_move_is_saved_and_logged(stage, host):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    block(tournament, T(9), T(9, 45))

    change_schedule([_move(match, field, 9, 30)], actor=host, confirmed_kinds={BLOCKED_PERIOD})

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)
    entry = log_entries(match, actor=host).last()
    assert (
        entry.changes_dict["confirmed_blocked_period"][1]
        == f"Ceremony (09:00-{at(tournament, 9, 45):%H:%M %Z})"
    )


@pytest.mark.parametrize("scope", ["info", "other-league"])
def facet_blocks_that_do_not_apply_do_not_ask(stage, scope):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    if scope == "info":
        block(tournament, T(9), T(9, 45), kind="info")
    else:
        block(tournament, T(9), T(9, 45), league=LeagueFactory(tournament=tournament))
    change_schedule([_move(match, field, 9, 30)])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)


# --- a confirmation covers only the warning kinds the host was shown (U019) ------------------


test_event_block_scheduling_part_1 = scenario("stage", "host")
test_event_block_scheduling_part_2 = scenario(
    "stage",
    facets=[
        facet_grid_after_a_block,
        facet_auto_place_never_overlaps_a_blocked_period,
        facet_an_info_block_does_not_stop_placement,
        facet_a_lunch_block_does_not_move_a_match_that_cannot_avoid_it,
        facet_changing_grid_after_later_moves_nothing,
        facet_a_changed_slot_length_in_a_blocked_period_still_asks,
    ],
)
