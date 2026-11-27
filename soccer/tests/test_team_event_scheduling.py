"""Team events in auto-place, hand edits, the problems scan and lunch (#435 E3)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import TeamEvent
from core.tests.factories import TeamFactory, make_event_block
from soccer.models import Match
from soccer.schedule import problems as schedule_problems
from soccer.schedule.autoplace import autoplace_stage, predict_autoplace
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.report import UnplacedReason
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)

pytestmark = pytest.mark.django_db


def event(tournament, start, end, *, teams=(), leagues=(), field=None, name="Interview", **kwargs):
    row = TeamEvent.objects.create(
        tournament=tournament,
        name=name,
        starts_at=at(tournament, *start),
        ends_at=at(tournament, *end),
        **kwargs,
    )
    if field:
        row.fields.set([field])
    row.teams.set(teams)
    row.leagues.set(leagues)
    return row


def no_rest(tournament):
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


def start_of(match):
    return Match.objects.get(pk=match.pk).scheduled_start


@pytest.fixture
def setup(tournament, league, stage):
    slot_25(tournament)
    no_rest(tournament)
    pitch = open_field(tournament, start=datetime.time(9), end=datetime.time(12))
    team = TeamFactory(league=league, name="Alpha")
    return tournament, league, stage, pitch, team


# --- auto-place ------------------------------------------------------------------------


def test_auto_place_goes_around_a_teams_event(setup):
    tournament, _league, stage, _pitch, team = setup
    event(tournament, (9, 0), (9, 25), teams=[team])
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=team.league))
    autoplace_stage(stage, n_referees_per_match=0)
    assert start_of(match) == at(tournament, 9, 25)  # the 25-minute grid


def test_a_draft_event_blocks_and_a_cancelled_one_does_not(setup):
    tournament, _league, stage, _pitch, team = setup
    event(tournament, (9, 0), (9, 25), teams=[team])
    event(tournament, (9, 25), (9, 50), teams=[team], status="cancelled")
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=team.league))
    autoplace_stage(stage, n_referees_per_match=0)
    assert start_of(match) == at(tournament, 9, 25)


def test_a_league_event_keeps_every_team_of_the_league_busy(setup):
    tournament, league, stage, _pitch, _team = setup
    event(tournament, (9, 0), (9, 50), leagues=[league], name="Ceremony")
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    assert start_of(match) == at(tournament, 9, 50)


def test_an_event_holding_a_table_blocks_it_for_every_team(setup):
    tournament, _league, stage, pitch, _team = setup
    event(tournament, (9, 0), (9, 50), field=pitch, name="Technical challenge")
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    assert start_of(match) == at(tournament, 9, 50)


def test_no_rest_gap_is_added_around_an_event(setup):
    tournament, _league, stage, _pitch, team = setup
    template = tournament.schedule_template
    template.rest_free_slots = 2
    template.save()
    event(tournament, (9, 0), (9, 25), teams=[team])
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=team.league))
    autoplace_stage(stage, n_referees_per_match=0)
    assert start_of(match) == at(tournament, 9, 25)  # rest counts games only


def test_a_match_placeable_only_through_an_event_becomes_team_event(setup):
    tournament, league, stage, pitch, team = setup
    # The only table window is 09:00-09:25 and the team is in an interview then.
    from soccer.models import FieldAvailability

    FieldAvailability.objects.filter(field=pitch).delete()
    FieldAvailability.objects.create(
        field=pitch,
        date=tournament.start_date,
        starts_at=datetime.time(9),
        ends_at=datetime.time(9, 25),
    )
    event(tournament, (9, 0), (9, 20), teams=[team], name="Jury talk")
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=league))
    report = autoplace_stage(stage, n_referees_per_match=0)
    (unplaced,) = report.unplaced
    assert unplaced.reason is UnplacedReason.TEAM_EVENT
    assert "Jury talk" in unplaced.detail["message"]
    assert start_of(match) is None
    # The host can still place it by hand and confirm.
    assert predict_autoplace(stage).unplaced[0].reason is UnplacedReason.TEAM_EVENT


def test_preload_query_count_does_not_grow_with_events(setup, django_assert_max_num_queries):
    tournament, league, stage, _pitch, team = setup
    for hour_offset in range(3):
        event(tournament, (9 + hour_offset, 0), (9 + hour_offset, 10), teams=[team])
    event(tournament, (12, 0), (12, 5), leagues=[league], name="First league calendar item")
    _build_preload(stage)
    with CaptureQueriesContext(connection) as few:
        _build_preload(stage)
    for index in range(20):
        event(tournament, (13, index), (13, index + 1), leagues=[league], name=f"E{index}")
    with CaptureQueriesContext(connection) as many:
        _build_preload(stage)
    assert len(many) == len(few)


# --- hand edits ------------------------------------------------------------------------


def _move(match, pitch, hour, minute=0):
    return ScheduleChange(
        match, match.version, at(match.stage.league.tournament, hour, minute), pitch
    )


def test_a_hand_move_over_an_event_warns_then_confirms_and_logs(setup, host):
    tournament, league, stage, pitch, team = setup
    event(tournament, (10, 0), (10, 30), teams=[team], name="Jury talk")
    match = scheduled_match(
        stage,
        field=pitch,
        start=at(tournament, 9),
        home_team=team,
        away_team=TeamFactory(league=league),
    )
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, pitch, 10, 10)], persist=False)
    assert error.value.needs_confirm
    assert "Jury talk (10:00-10:30)" in error.value.errors[0]
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    change_schedule(
        [_move(match, pitch, 10, 10)],
        actor=host,
        confirmed_kinds={schedule_problems.TEAM_EVENT_OVERLAP},
    )
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 10, 10)
    entry = LogEntry.objects.filter(object_pk=str(match.pk), actor=host).latest("pk")
    assert "Jury talk" in entry.changes_dict["confirmed_team_event"][1]


def test_a_hand_move_onto_a_table_an_event_holds_warns(setup):
    tournament, _league, stage, pitch, _team = setup
    event(tournament, (10, 0), (10, 30), field=pitch, name="Challenge")
    match = scheduled_match(stage, field=pitch, start=at(tournament, 9))
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, pitch, 10, 0)], persist=False)
    assert error.value.needs_confirm and "held by Challenge" in error.value.errors[0]


def test_a_hand_move_clear_of_events_needs_no_confirmation(setup):
    tournament, league, stage, pitch, team = setup
    event(tournament, (10, 0), (10, 30), teams=[team])
    match = scheduled_match(
        stage,
        field=pitch,
        start=at(tournament, 9),
        home_team=team,
        away_team=TeamFactory(league=league),
    )
    change_schedule([_move(match, pitch, 10, 30)])
    assert start_of(match) == at(tournament, 10, 30)


# --- the problems scan -----------------------------------------------------------------


def test_the_problems_scan_lists_both_event_kinds(setup):
    tournament, league, stage, pitch, team = setup
    event(tournament, (9, 0), (9, 30), teams=[team], name="Jury talk")
    event(tournament, (9, 0), (9, 30), field=pitch, name="Challenge")
    scheduled_match(
        stage,
        field=pitch,
        start=at(tournament, 9, 10),
        home_team=team,
        away_team=TeamFactory(league=league),
    )
    kinds = {(p.kind, p.detail) for p in schedule_problems.detect(tournament)}
    assert (schedule_problems.TEAM_EVENT_OVERLAP, "Jury talk") in kinds
    assert (schedule_problems.FIELD_EVENT_OVERLAP, "Challenge") in kinds


def test_the_problems_scan_ignores_cancelled_events(setup):
    tournament, _league, stage, pitch, team = setup
    event(tournament, (9, 0), (9, 30), teams=[team], status="cancelled")
    scheduled_match(stage, field=pitch, start=at(tournament, 9, 10), home_team=team)
    assert not schedule_problems.detect(tournament)


# --- lunch -----------------------------------------------------------------------------


def test_an_event_counts_as_busy_when_looking_for_a_lunch_gap(setup):
    tournament, league, stage, pitch, team = setup
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind=TeamEvent.Kind.LUNCH,
    )
    from soccer.models import FieldAvailability

    FieldAvailability.objects.filter(field=pitch).delete()
    FieldAvailability.objects.create(
        field=pitch,
        date=tournament.start_date,
        starts_at=datetime.time(9),
        ends_at=datetime.time(13),
    )
    # The team is in an interview 10:00-10:35; its only free lunch time left is 10:35-11:00,
    # one slot (25 min). A match there would take the last gap.
    event(tournament, (10, 0), (10, 35), teams=[team])
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=league))
    autoplace_stage(stage, n_referees_per_match=0)
    assert not (at(tournament, 10, 35) <= start_of(match) < at(tournament, 11))


# --- the people running an event are not sent to referee then (#435) -------------------


def test_auto_place_does_not_assign_a_referee_during_an_event_they_run(setup):
    tournament, league, stage, _pitch, _team = setup
    busy = eligible_referee(league, person__first_name="Busy", person__last_name="Judge")
    free = eligible_referee(league, person__first_name="Free", person__last_name="Judge")
    row = event(tournament, (9, 0), (9, 25), teams=[TeamFactory(league=league)])
    row.staff_referees.add(busy)
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=1)
    assert start_of(match) == at(tournament, 9)
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [free.pk]


def test_an_account_running_an_event_counts_as_its_referee_for_auto_place(setup):
    from core.tests.factories import UserFactory

    tournament, league, stage, _pitch, _team = setup
    user = UserFactory()
    busy = eligible_referee(league, person__user=user)
    free = eligible_referee(league)
    row = event(tournament, (9, 0), (9, 25), teams=[TeamFactory(league=league)])
    row.staff_users.add(user)
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=1)
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [free.pk]
    assert busy.pk != free.pk


def test_a_referee_is_free_again_once_their_event_is_over_or_cancelled(setup):
    tournament, league, stage, _pitch, _team = setup
    only = eligible_referee(league)
    over = event(tournament, (9, 0), (9, 25), teams=[TeamFactory(league=league)], name="Done")
    over.staff_referees.add(only)
    gone = event(
        tournament, (9, 25), (9, 50), teams=[TeamFactory(league=league)], status="cancelled"
    )
    gone.staff_referees.add(only)
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=1)
    # The only referee is busy 09:00-09:25, so the match goes to 09:25 with them (the
    # cancelled event no longer holds them).
    assert start_of(match) == at(tournament, 9, 25)
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [only.pk]


def test_a_hand_assignment_over_the_referees_own_event_warns_then_confirms(setup, host):
    tournament, league, stage, pitch, _team = setup
    ref = eligible_referee(league, person__first_name="Rita", person__last_name="Ref")
    row = event(tournament, (10, 0), (10, 30), teams=[TeamFactory(league=league)], name="Jury")
    row.staff_referees.add(ref)
    match = scheduled_match(stage, field=pitch, start=at(tournament, 9))
    change = ScheduleChange(match, match.version, at(tournament, 10, 5), pitch, referees=[ref])
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([change], persist=False)
    assert error.value.needs_confirm and "Rita runs Jury (10:00-10:30)" in error.value.errors[0]
    change_schedule([change], actor=host, confirmed_kinds={schedule_problems.TEAM_EVENT_OVERLAP})
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [ref.pk]


def test_a_hand_assignment_over_a_run_the_referee_judges_warns(setup):
    """A referee who judges a Rescue run with the same account is busy then, as the run move
    check already says from the other side (rescue.calendar_moves)."""
    from core.tests.factories import UserFactory
    from rescue.models import RunPerson
    from rescue.tests.factories import RescueRunFactory
    from rescue.tests.views_helpers import _run_stage

    tournament, league, stage, pitch, _team = setup
    ref = eligible_referee(league, person__first_name="Rita", person__last_name="Ref")
    ref.person.user = UserFactory()
    ref.person.save()
    run = RescueRunFactory(stage=_run_stage(tournament), start_time=at(tournament, 10))
    RunPerson.objects.create(run=run, user=ref.person.user)
    match = scheduled_match(stage, field=pitch, start=at(tournament, 9))
    change = ScheduleChange(match, match.version, at(tournament, 10, 5), pitch, referees=[ref])
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([change], persist=False)
    assert error.value.needs_confirm and f"Rita runs run {run.pk}" in error.value.errors[0]
