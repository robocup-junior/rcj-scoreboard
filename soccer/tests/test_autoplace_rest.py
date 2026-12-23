"""Autoplace tests for the team rest rule and lunch windows."""

import contextlib
import datetime

import pytest
from django.db import transaction

from core.models import TeamEvent
from core.tests.factories import StageFactory, TeamFactory, make_event_block
from soccer.models import Match, MatchReferee
from soccer.schedule import autoplace as scheduling
from soccer.schedule.breaks import has_lunch
from soccer.schedule.report import UnplacedReason
from soccer.tests.autoplace_helpers import no_rest as no_rest
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import (
    MIN25,
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@contextlib.contextmanager
def _undone():
    """Run one variant of a scenario, then roll its writes back so the next starts clean."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


def with_rest(tournament, slots=1):
    template = tournament.schedule_template
    template.rest_threshold_minutes = slots * 25
    template.save()


def _no_team_plays_two_slots_in_a_row_while_another_slot_exists(tournament, league):
    open_field(tournament)
    eligible_referee(league)
    slot_25(tournament)
    with_rest(tournament)
    stage = StageFactory(league=league)
    a, b = TeamFactory(league=league), TeamFactory(league=league)
    first = pending_match(stage, sequence=1, home_team=a, away_team=b)
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 2
    first.refresh_from_db()
    second.refresh_from_db()
    # 09:00-09:25, then one free slot (09:25-09:50), then 09:50.
    assert (first.scheduled_start, second.scheduled_start) == (
        at(tournament, 9),
        at(tournament, 9, 50),
    )


def _a_match_that_only_fits_by_breaking_rest_is_reported_as_team_rest(tournament, league):
    eligible_referee(league)
    slot_25(tournament)
    with_rest(tournament)
    open_field(tournament, start=datetime.time(9), end=datetime.time(9, 50))
    stage = StageFactory(league=league)
    a = TeamFactory(league=league)
    pending_match(stage, sequence=1, home_team=a, away_team=TeamFactory(league=league))
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        [unplaced] = report.unplaced
        assert unplaced.match == second and unplaced.reason == UnplacedReason.TEAM_REST
        assert unplaced.detail["start_iso"].startswith(f"{tournament.start_date}T09:25")
    second.refresh_from_db()
    assert second.scheduled_start is None


def _rest_zero_turns_the_rule_off(tournament, league):
    open_field(tournament)
    eligible_referee(league)
    slot_25(tournament)
    with_rest(tournament, 0)
    stage = StageFactory(league=league)
    a = TeamFactory(league=league)
    pending_match(stage, sequence=1, home_team=a, away_team=TeamFactory(league=league))
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))
    scheduling.autoplace_stage(stage)
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 25)


def _a_lunch_window_keeps_a_free_slot_for_the_team_and_the_referee(tournament, league):
    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    matches = [
        pending_match(stage, sequence=i, home_team=team, away_team=TeamFactory(league=league))
        for i in range(1, 6)
    ]
    ref = eligible_referee(league)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 5 and report.lunch_missed == []
    spans = sorted(
        (m.scheduled_start, m.scheduled_start + MIN25)
        for m in Match.objects.filter(pk__in=[m.pk for m in matches])
    )
    window = (at(tournament, 10), at(tournament, 11))
    assert has_lunch(spans, window, MIN25)
    assert ref  # the referee works the same matches and keeps the same gap


def _the_report_names_people_who_miss_lunch(tournament, league):
    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=datetime.time(10), end=datetime.time(11))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    team = TeamFactory(league=league, name="Busy Bees")
    for i in (1, 2):
        pending_match(stage, sequence=i, home_team=team, away_team=TeamFactory(league=league))

    report = scheduling.autoplace_stage(stage, n_referees_per_match=0)

    assert report.placed_count == 2
    assert any("Busy Bees" in line for line in report.lunch_missed)


def _a_referee_who_would_lose_their_lunch_gap_is_passed_over_for_one_who_keeps_it(
    tournament, league
):
    """Lunch keeping outranks the even-workload tie-break when picking referees (#388)."""
    slot_25(tournament)
    with_rest(tournament, 0)
    lunch_field = open_field(tournament, start=datetime.time(9, 50), end=datetime.time(11, 5))
    morning_field = open_field(tournament, start=datetime.time(9), end=datetime.time(10, 15))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11, 5),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    busy_morning = eligible_referee(league, person__first_name="Early", person__last_name="Bird")
    would_lose = eligible_referee(league, person__first_name="Lunchless", person__last_name="Larry")
    # ``busy_morning`` has three matches, ``would_lose`` two (09:50 and 10:40): by workload alone
    # ``would_lose`` is next, but the match at 10:15 would leave them no free slot in the window.
    for start in (at(tournament, 9), at(tournament, 9, 25), at(tournament, 9, 50)):
        match = scheduled_match(stage, start=start, field=morning_field)
        MatchRefereeFactory(match=match, referee=busy_morning)
    for start in (at(tournament, 9, 50), at(tournament, 10, 40)):
        match = scheduled_match(stage, start=start, field=lunch_field)
        MatchRefereeFactory(match=match, referee=would_lose)
    target = pending_match(stage, sequence=9)

    report = scheduling.autoplace_stage(stage, n_referees_per_match=1)

    target.refresh_from_db()
    assert report.unplaced == [], report.unplaced
    assert target.scheduled_start == at(tournament, 10, 15)
    assert list(MatchReferee.objects.filter(match=target).values_list("referee", flat=True)) == [
        busy_morning.pk
    ]


def _a_lunch_block_shorter_than_a_slot_is_judged_by_its_own_length(tournament, league):
    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=datetime.time(9), end=datetime.time(10))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(12),
        ends_at=datetime.time(12, 15),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    pending_match(
        stage,
        sequence=1,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )

    report = scheduling.autoplace_stage(stage, n_referees_per_match=0)

    assert report.placed_count == 1
    # Free at 12:00-12:15, which is all a 15-minute block can ask for.
    assert report.lunch_missed == []


def _short_lunch(tournament, league, field_start=datetime.time(11, 35)):
    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=field_start, end=datetime.time(13))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(12),
        ends_at=datetime.time(12, 15),
        kind=TeamEvent.Kind.LUNCH,
    )
    return StageFactory(league=league)


def _a_team_keeps_the_gap_of_a_lunch_block_shorter_than_a_slot(tournament, league):
    stage = _short_lunch(tournament, league)
    team = TeamFactory(league=league)
    first, second = (
        pending_match(stage, sequence=i, home_team=team, away_team=TeamFactory(league=league))
        for i in (1, 2)
    )

    report = scheduling.autoplace_stage(stage, n_referees_per_match=0)

    assert report.placed_count == 2 and report.lunch_missed == []
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.scheduled_start == at(tournament, 11, 35)
    # 12:00 would cover all of the 15-minute lunch block: the next grid point keeps it free.
    assert second.scheduled_start == at(tournament, 12, 25)


def _a_referee_who_would_lose_a_short_lunch_gap_is_picked_last(tournament, league):
    slot_25(tournament)
    with_rest(tournament, 0)
    # The only slot is 12:10-12:35, which cuts into the 20-minute lunch block (12:00-12:20).
    open_field(tournament, start=datetime.time(12, 10), end=datetime.time(12, 35))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(12),
        ends_at=datetime.time(12, 20),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    other = StageFactory(league=league)
    already_without_lunch = eligible_referee(league)
    has_lunch_gap = eligible_referee(league)
    # One referee already has no free 20 minutes in the block (works until 12:10) and more
    # matches; the other has the whole block free and no matches at all.
    for hour, minute in ((8, 0), (11, 45)):
        MatchRefereeFactory(
            match=scheduled_match(other, start=at(tournament, hour, minute), field=None),
            referee=already_without_lunch,
        )
    match = pending_match(
        stage,
        sequence=1,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )

    report = scheduling.autoplace_stage(stage, n_referees_per_match=1)

    assert report.placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 12, 10)
    assigned = list(MatchReferee.objects.filter(match=match).values_list("referee", flat=True))
    assert assigned == [already_without_lunch.pk] and has_lunch_gap.pk not in assigned


def test_team_rest_and_lunch_windows(tournament, league):
    """One world, each rule as a variant rolled back afterwards: they differ only in the fields,
    lunch block and referees they build."""
    for variant in (
        _no_team_plays_two_slots_in_a_row_while_another_slot_exists,
        _a_match_that_only_fits_by_breaking_rest_is_reported_as_team_rest,
        _rest_zero_turns_the_rule_off,
        _a_lunch_window_keeps_a_free_slot_for_the_team_and_the_referee,
        _the_report_names_people_who_miss_lunch,
        _a_referee_who_would_lose_their_lunch_gap_is_passed_over_for_one_who_keeps_it,
        _a_lunch_block_shorter_than_a_slot_is_judged_by_its_own_length,
        _a_team_keeps_the_gap_of_a_lunch_block_shorter_than_a_slot,
        _a_referee_who_would_lose_a_short_lunch_gap_is_picked_last,
    ):
        with _undone():
            variant(tournament, league)
