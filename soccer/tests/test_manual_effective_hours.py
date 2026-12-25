"""Manual changes respect each league's hours and explicitly closed tables."""

import datetime as dt

import pytest

from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.calendar import moves as calendar_moves
from soccer.models import FieldHoursDay
from soccer.schedule import problems as schedule_problems
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, swap_changes
from soccer.schedule.warnings import OUTSIDE_WINDOW
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.schedule_changes_helpers import change_schedule
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _mixed_league_swap_checks_each_leagues_hours(tournament, reverse, surface):
    a_league = LeagueFactory(
        tournament=tournament, abbrev="LA", day_starts_at=dt.time(9), day_ends_at=dt.time(12)
    )
    b_league = LeagueFactory(
        tournament=tournament, abbrev="LB", day_starts_at=dt.time(13), day_ends_at=dt.time(18)
    )
    a = scheduled_match(
        StageFactory(league=a_league),
        field=open_field(tournament, end=dt.time(18)),
        start=at(tournament, 9),
    )
    b = scheduled_match(
        StageFactory(league=b_league),
        field=open_field(tournament, end=dt.time(18)),
        start=at(tournament, 14),
    )
    changes = swap_changes(b, a) if reverse else swap_changes(a, b)
    if surface == "preview":
        assert {
            pk for pk, kind in calendar_moves.evaluate(changes).accepted if kind == OUTSIDE_WINDOW
        } == {a.pk, b.pk}
    else:
        # Accepting the first match's warning cannot waive the second match's own hours.
        accepted = {(changes[0].match.pk, OUTSIDE_WINDOW)}
        with pytest.raises(ScheduleChangeError):
            change_schedule(changes, accepted_problems=accepted)
        change_schedule(changes, accepted_problems={(a.pk, OUTSIDE_WINDOW), (b.pk, OUTSIDE_WINDOW)})
        a.refresh_from_db()
        b.refresh_from_db()
        assert a.scheduled_start == at(tournament, 14) and b.scheduled_start == at(tournament, 9)


def _manual_move_and_detection_distinguish_closed_from_unset(tournament, league, stage, state):
    tournament.end_date = tournament.start_date
    tournament.save()
    if state == "empty_intersection":
        league.day_starts_at, league.day_ends_at = dt.time(9), dt.time(12)
        league.save()
        table = open_field(tournament, start=dt.time(13), end=dt.time(18))
    else:
        table = FieldFactory(tournament=tournament)
        if state == "closed":
            FieldHoursDay.objects.create(field=table, date=tournament.start_date)
    match = scheduled_match(stage, field=table, start=at(tournament, 9))
    changes = [ScheduleChange(match, match.version, at(tournament, 10), table)]
    outside = [
        kind for _, kind in calendar_moves.evaluate(changes).accepted if kind == OUTSIDE_WINDOW
    ]
    detected = [p for p in schedule_problems.detect(tournament) if p.kind == OUTSIDE_WINDOW]
    if state == "unset":
        assert not outside and not detected
        change_schedule(changes)
    else:
        assert outside == [OUTSIDE_WINDOW]
        assert [p.match.pk for p in detected] == [match.pk]
        with pytest.raises(ScheduleChangeError):
            change_schedule(changes)
        match.refresh_from_db()
        assert match.scheduled_start == at(tournament, 9)
        change_schedule(changes, accepted_problems={(match.pk, OUTSIDE_WINDOW)})
        match.refresh_from_db()
        assert match.scheduled_start == at(tournament, 10)


def test_manual_effective_hours(tournament, league, stage):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            (_manual_move_and_detection_distinguish_closed_from_unset, {"state": "closed"}),
            (
                _manual_move_and_detection_distinguish_closed_from_unset,
                {"state": "empty_intersection"},
            ),
            (_manual_move_and_detection_distinguish_closed_from_unset, {"state": "unset"}),
            *[
                (_mixed_league_swap_checks_each_leagues_hours, case)
                for case in (
                    {"reverse": False, "surface": "preview"},
                    {"reverse": False, "surface": "service"},
                    {"reverse": True, "surface": "service"},
                )
            ],
        ],
        tournament=tournament,
        league=league,
        stage=stage,
    )
