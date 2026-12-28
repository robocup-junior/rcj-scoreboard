"""Referee import parser: assignment problems, name lookups and which problems block."""

import datetime

import pytest

from core.referees.csv_import import assignment_problems, normalize_name
from core.tests.factories import TeamFactory
from core.tests.referee_import_parser_helpers import _day, _parse, _tz
from soccer.models import Match, MatchReferee
from soccer.referees.assignments import assign_referee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


# --- assignment_problems -------------------------------------------------------------


@pytest.fixture
def assigned(tournament, league, stage):
    """Mia is assigned to scheduled IR#1:3 and is valid for it in every respect."""
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(
        stage=stage, code="IR#1:3", scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    MatchRefereeFactory(match=match, referee=ref)  # adds eligibility and a covering window
    return ref, match


def _file_row(tournament, window="09:00-12:00", leagues="IR", active="yes", teams=""):
    day = _day(tournament)
    return _parse(tournament, f'Mia,Schulz,{active},,{leagues},"{day} {window}",{teams}').rows[0]


@pytest.mark.sweep
def test_assignment_problems_the_file_introduces_block_the_overwrite(tournament, league, assigned):
    ref, match = assigned
    row = _file_row(tournament, leagues="")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:3 but would no longer be eligible for IR"
    )
    row = _file_row(tournament)
    assert (row.action, row.errors) == ("update", {}), "the file keeps everything"
    row = _file_row(tournament, active="no")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:3 but would no longer be active"
    )
    day = datetime.date.fromisoformat(_day(tournament))
    start = datetime.datetime.combine(day, datetime.time(10), _tz(tournament))
    row = _file_row(tournament, window="13:00-17:00")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        f"Mia Schulz is assigned to IR#1:3 but would no longer be available "
        f"{start:%a} {start.day} {start:%b} 10:00 {start:%Z}"
    )
    row = _file_row(tournament, window="09:00-10:20")  # the window must cover the whole match
    assert "no longer be available" in row.errors["assignments"]

    # A new team conflict lists the assignment it unassigns.
    row = _file_row(tournament, teams=match.home_team.name)
    assert (row.action, row.errors) == ("update", {})
    assert row.data["unassign_match_ids"] == [match.pk]
    assert row.warnings["unassign"] == (
        f"from IR#1:3 (conflict with {match.home_team.name}) when imported"
    )

    # The function itself.
    ok = {
        "active": True,
        "league_ids": [league.pk],
        "windows": [
            [
                (match.scheduled_start - datetime.timedelta(hours=1)).isoformat(),
                (match.scheduled_start + datetime.timedelta(hours=1)).isoformat(),
            ]
        ],
        "conflict_team_ids": [],
    }
    assert assignment_problems(ref, ok) == []
    bad = {**ok, "active": False, "league_ids": []}
    assert assignment_problems(ref, bad) == [
        "Mia Schulz is assigned to IR#1:3 but would no longer be active",
        "Mia Schulz is assigned to IR#1:3 but would no longer be eligible for IR",
    ]

    # A played match is left alone and not reported.
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    row = _file_row(tournament, teams=match.home_team.name)
    assert "unassign_match_ids" not in row.data
    assert "unassign" not in row.warnings
    row = _file_row(tournament, leagues="", active="no")
    assert (row.action, row.errors) == ("update", {})


def test_the_check_uses_the_template_duration_when_a_match_has_none(tournament, league, stage):
    ref = RefereeFactory(tournament=tournament, person__first_name="Tom", person__last_name="Dur")
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(stage=stage, code="IR#1:4", scheduled_start=start, duration=None)
    PersonAvailabilityFactory(
        referee=ref,
        starts_at=start - datetime.timedelta(hours=1),
        ends_at=start + datetime.timedelta(hours=3),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    MatchReferee.objects.create(match=match, referee=ref)
    duration = tournament.schedule_template.default_match_duration
    data = {
        "active": True,
        "league_ids": [league.pk],
        "windows": [
            [start.isoformat(), (start + duration - datetime.timedelta(minutes=1)).isoformat()]
        ],
        "conflict_team_ids": [],
    }
    assert len(assignment_problems(ref, data)) == 1
    data["windows"][0][1] = (start + duration).isoformat()
    assert assignment_problems(ref, data) == []


@pytest.mark.sweep
def test_normalize_name():
    assert normalize_name("  Jonas   WEBER ") == "jonas weber"
    assert normalize_name("Wéber") == "wéber"


def test_cannot_host_reads_commas_semicolons_and_comma_names(tournament, league):
    robonauts = TeamFactory(league=league, name="Robonauts")
    twins = TeamFactory(league=league, name="Twins")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Robonauts, Twins"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [robonauts.pk, twins.pk]
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Robonauts, Nope"').rows
    assert row.errors["cannot_host"] == 'unknown team "Nope"'
    bots = TeamFactory(league=league, name="Bots, Inc")  # the whole cell is tried as one name first
    TeamFactory(league=league, name="Bots")
    TeamFactory(league=league, name="Inc")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Bots, Inc"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [bots.pk]
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Bots, Inc; Robonauts, Twins"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [bots.pk, robonauts.pk, twins.pk]


# --- only problems the file introduces block ---------------------------------------


@pytest.fixture
def assigned_without_checks(tournament, league, stage):
    """Mia is assigned to IR#1:5 by the Assign button, which skips the availability and
    eligibility checks: she has no windows and no leagues, so the assignment is already
    "invalid" before any import."""
    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(
        stage=stage, code="IR#1:5", scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    assign_referee(match, ref)
    return ref, match


def test_only_the_problem_the_file_introduces_blocks(tournament, league, assigned_without_checks):
    ref, _ = assigned_without_checks
    # Experience changes, so the row is an update and its assignments are re-checked.
    (row,) = _parse(
        tournament, "Mia,Schulz,,4", header="first_name,last_name,eligible_leagues,experience"
    ).rows
    assert (row.action, row.errors) == ("update", {})  # the pre-existing problems do not block
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    # She still has no window (pre-existing); the file now also drops IR (new).
    (row,) = _parse(tournament, "Mia,Schulz,", header="first_name,last_name,eligible_leagues").rows
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:5 but would no longer be eligible for IR"
    )
