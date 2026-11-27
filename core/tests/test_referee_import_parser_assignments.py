"""Referee import parser: assignment problems, name lookups and which problems block."""

import datetime

import pytest

from core.referees.csv_import import (
    normalize_name,
)
from core.tests.factories import TeamFactory
from core.tests.referee_import_parser_helpers import _day, _parse, _tz
from soccer.models import Match
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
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


def test_assignment_problems_block_overwrite(tournament, assigned):
    row = _file_row(tournament, leagues="")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:3 but would no longer be eligible for IR"
    )


def test_assignment_ok_when_file_keeps_everything(tournament, assigned):
    row = _file_row(tournament)
    assert (row.action, row.errors) == ("update", {})


def test_assignment_problem_inactive(tournament, assigned):
    row = _file_row(tournament, active="no")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:3 but would no longer be active"
    )


def test_assignment_problem_window_not_covering(tournament, assigned):
    row = _file_row(tournament, window="13:00-17:00")
    assert row.action == "error"
    assert row.errors["assignments"] == (
        f"Mia Schulz is assigned to IR#1:3 but would no longer be available "
        f"{_day(tournament)} 10:00-10:30"
    )


def test_assignment_problem_window_must_cover_whole_match(tournament, assigned):
    row = _file_row(tournament, window="09:00-10:20")
    assert "no longer be available" in row.errors["assignments"]


def test_new_team_conflict_lists_the_assignment_it_unassigns(tournament, league, assigned):
    _, match = assigned
    row = _file_row(tournament, teams=match.home_team.name)
    assert (row.action, row.errors) == ("update", {})
    assert row.data["unassign_match_ids"] == [match.pk]
    assert row.warnings["unassign"] == (
        f"from IR#1:3 (conflict with {match.home_team.name}) when imported"
    )


def test_team_conflict_leaves_played_matches_alone(tournament, league, assigned):
    _, match = assigned
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    row = _file_row(tournament, teams=match.home_team.name)
    assert "unassign_match_ids" not in row.data
    assert "unassign" not in row.warnings


def test_completed_match_is_not_reported(tournament, assigned):
    _, match = assigned
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    row = _file_row(tournament, leagues="", active="no")
    assert (row.action, row.errors) == ("update", {})


def test_assignment_problems_function_direct(tournament, league, assigned):
    from core.referees.csv_import import assignment_problems

    ref, match = assigned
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


def test_assignment_check_uses_template_duration_when_match_has_none(tournament, league, stage):
    from core.referees.csv_import import assignment_problems

    ref = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10, 0), tzinfo=_tz(tournament)
    )
    match = MatchFactory(stage=stage, code="IR#1:4", scheduled_start=start, duration=None)
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=start - datetime.timedelta(hours=1),
        ends_at=start + datetime.timedelta(hours=3),
    )
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    from soccer.models import MatchReferee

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


def test_normalize_name():
    assert normalize_name("  Jonas   WEBER ") == "jonas weber"
    assert normalize_name("Wéber") == "wéber"


def test_lookups_are_batched(tournament, league, django_assert_num_queries):
    for i in range(10):
        RefereeFactory(tournament=tournament, person__first_name=f"Ref{i}", person__last_name="Old")
    rows = [f"Ref{i},Old,,,IR,," for i in range(10)] + [f"New{i},Ref,,,IR,," for i in range(10)]
    # leagues, teams, referees, 3 existing-state tables, scheduled assignments
    with django_assert_num_queries(7):
        result = _parse(tournament, *rows)
    assert result.summary == {"create": 10, "update": 10, "unchanged": 0, "error": 0}


def test_cannot_host_accepts_comma_separated_names(tournament, league):
    robonauts = TeamFactory(league=league, name="Robonauts")
    twins = TeamFactory(league=league, name="Twins")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Robonauts, Twins"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [robonauts.pk, twins.pk]


def test_cannot_host_whole_cell_is_tried_as_one_name_first(tournament, league):
    bots = TeamFactory(league=league, name="Bots, Inc")
    TeamFactory(league=league, name="Bots")
    TeamFactory(league=league, name="Inc")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Bots, Inc"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [bots.pk]


def test_cannot_host_mixes_semicolons_commas_and_comma_names(tournament, league):
    robonauts = TeamFactory(league=league, name="Robonauts")
    twins = TeamFactory(league=league, name="Twins")
    bots = TeamFactory(league=league, name="Bots, Inc")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Bots, Inc; Robonauts, Twins"').rows
    assert row.errors == {}
    assert row.data["conflict_team_ids"] == [bots.pk, robonauts.pk, twins.pk]


def test_cannot_host_unknown_part_of_comma_list_is_named(tournament, league):
    TeamFactory(league=league, name="Robonauts")
    (row,) = _parse(tournament, 'Mia,Schulz,,,,,"Robonauts, Nope"').rows
    assert row.errors["cannot_host"] == 'unknown team "Nope"'


# --- only problems the file introduces block ---------------------------------------


@pytest.fixture
def assigned_without_checks(tournament, league, stage):
    """Mia is assigned to IR#1:5 by the Assign button, which skips the availability and
    eligibility checks: she has no windows and no leagues, so the assignment is already
    "invalid" before any import."""
    from soccer.referees.assignments import assign_referee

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


def test_preexisting_assignment_problems_do_not_block(tournament, assigned_without_checks):
    # Experience changes, so the row is an update and its assignments are re-checked.
    (row,) = _parse(
        tournament, "Mia,Schulz,,4", header="first_name,last_name,eligible_leagues,experience"
    ).rows
    assert (row.action, row.errors) == ("update", {})


def test_only_the_problem_the_file_introduces_blocks(tournament, league, assigned_without_checks):
    ref, _ = assigned_without_checks
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    # She still has no window (pre-existing); the file now also drops IR (new).
    (row,) = _parse(tournament, "Mia,Schulz,", header="first_name,last_name,eligible_leagues").rows
    assert row.action == "error"
    assert row.errors["assignments"] == (
        "Mia Schulz is assigned to IR#1:5 but would no longer be eligible for IR"
    )
