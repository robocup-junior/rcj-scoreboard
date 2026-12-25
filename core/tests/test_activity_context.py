"""Context-aware categories and involvement of Activity entries (#399, 2026-10-29)."""

import datetime
import itertools
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import audit_context
from core.activity.filters import ActivityFilter
from inspection.tests import factories as isf
from soccer.tests import factories as sf
from soccer.tests.referee_api_helpers import mint_scorer_token

pytestmark = pytest.mark.django_db

CREATE, UPDATE = LogEntry.Action.CREATE, LogEntry.Action.UPDATE
_numbers = itertools.count(10)  # robot numbers are unique per team


def _entries(obj, action=None):
    qs = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(obj), object_pk=str(obj.pk)
    )
    return qs.filter(action=action) if action is not None else qs


def _latest(obj, action=None):
    return _entries(obj, action).latest("id").additional_data


def _game_marker(match):
    return {"context": "gameplay", "context_match": {"id": match.pk, "code": match.code}}


@pytest.fixture
def playing_match():
    """A match running right now (tournament days include today)."""
    match = sf.MatchFactory(
        scheduled_start=timezone.now() - datetime.timedelta(minutes=5),
        duration=datetime.timedelta(minutes=30),
    )
    tournament = match.stage.league.tournament
    today = timezone.now().astimezone(zoneinfo.ZoneInfo(tournament.timezone)).date()
    tournament.start_date = today - datetime.timedelta(days=1)
    tournament.end_date = today + datetime.timedelta(days=1)
    tournament.save()
    return match


# --- Robots ------------------------------------------------------------------------------


def _a_robot_is_setup_unless_written_from_a_game(playing_match):
    team = playing_match.home_team
    robot = isf.RobotFactory(team=team, number=next(_numbers))
    data = _latest(robot, CREATE)
    assert data["category"] == "setup"
    assert data["involves"]["team_ids"] == [team.pk]

    with audit_context(additional_data=_game_marker(playing_match)):
        other = isf.RobotFactory(team=team, number=2)
    data = _latest(other, CREATE)
    assert data["category"] == "gameplay"
    assert data["involves"]["team_ids"] == [team.pk]
    assert data["involves"]["match_id"] == playing_match.pk
    assert "context_match" not in data


@pytest.mark.sweep
def test_the_referee_api_marks_what_it_writes_as_gameplay_for_the_match(client):
    match = sf.MatchFactory()
    isf.LeagueInspectionFactory(league=match.stage.league, robots_per_team=2)
    robot = isf.RobotFactory(team=match.home_team, number=1)  # the payload names robot 1
    module = sf.ModuleFactory(
        tournament=match.stage.league.tournament, robot=robot, mac_address="A1:B2:C3:D4:E5:01"
    )
    token, raw, _ = mint_scorer_token(match)
    response = client.post(
        reverse("soccer_api:match_result"),
        data={
            "home_goals": 1,
            "away_goals": 0,
            "version": match.version,
            "idempotency_key": "k",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "A1:B2:C3:D4:E5:02", "connected": True}],
                "away": [],
            },
        },
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert response.status_code == 200
    module_data = _latest(module, UPDATE)
    assert module_data["category"] == "setup"
    assert module_data["involves"]["match_id"] == match.pk
    assert module_data["involves"]["team_ids"] == [match.home_team_id]

    # The result line names the link that submitted it, never the secret or the issuer.
    result = _latest(match, UPDATE)
    assert result["involves"]["link_ids"] == [token.pk]
    assert "user_ids" not in result["involves"]
    assert raw not in str(result)


@pytest.mark.sweep
def test_a_web_result_names_the_submitting_account(scorer_client, scorer, stage):
    match = sf.MatchFactory(stage=stage)
    url = reverse(
        "soccer:match_result_json",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    scorer_client.post(
        url,
        json.dumps({"home_goals": 1, "away_goals": 0, "version": match.version}),
        content_type="application/json",
    )
    involves = _latest(match, UPDATE)["involves"]
    assert involves["user_ids"] == [scorer.pk]
    assert "link_ids" not in involves


# --- Inspections -------------------------------------------------------------------------


def _an_inspection_on_a_tournament_day_is_gameplay(playing_match):
    robot = isf.RobotFactory(team=playing_match.home_team, number=next(_numbers))
    inspection = isf.InspectionFactory(
        robot=robot,
        inspection_date=playing_match.stage.league.tournament.start_date,
    )
    data = _latest(inspection, CREATE)
    assert data["category"] == "gameplay"
    assert data["involves"]["team_ids"] == [playing_match.home_team_id]


def _an_inspection_outside_the_event_days_is_setup(playing_match):
    robot = isf.RobotFactory(team=playing_match.home_team, number=next(_numbers))
    tournament = playing_match.stage.league.tournament
    inspection = isf.InspectionFactory(
        robot=robot, inspection_date=tournament.start_date - datetime.timedelta(days=30)
    )
    assert _latest(inspection, CREATE)["category"] == "setup"


def _an_inspection_in_the_game_context_involves_the_match(playing_match):
    robot = isf.RobotFactory(team=playing_match.home_team, number=next(_numbers))
    with audit_context(additional_data=_game_marker(playing_match)):
        inspection = isf.InspectionFactory(
            robot=robot, inspection_date=playing_match.stage.league.tournament.start_date
        )
    data = _latest(inspection, CREATE)
    assert (data["category"], data["involves"]["match_id"]) == ("gameplay", playing_match.pk)


# --- Modules -----------------------------------------------------------------------------


def _a_module_is_setup_and_carries_its_team():
    robot = isf.RobotFactory()
    module = sf.ModuleFactory(tournament=robot.team.league.tournament, robot=robot)
    data = _latest(module, CREATE)
    assert data["category"] == "setup"
    assert data["involves"]["team_ids"] == [robot.team_id]
    assert "match_id" not in data["involves"]


def _a_module_assigned_while_the_match_runs_involves_the_match(playing_match):
    team = playing_match.home_team
    robot = isf.RobotFactory(team=team, number=next(_numbers))
    module = sf.ModuleFactory(tournament=team.league.tournament)
    module.robot = robot
    module.save()
    data = _latest(module, UPDATE)
    assert data["category"] == "setup"
    assert data["involves"]["match_id"] == playing_match.pk
    assert data["involves"]["match_code"] == playing_match.code


def _a_module_assigned_outside_a_match_does_not(playing_match):
    playing_match.scheduled_start = timezone.now() + datetime.timedelta(hours=1)
    playing_match.save()
    robot = isf.RobotFactory(team=playing_match.home_team, number=next(_numbers))
    module = sf.ModuleFactory(tournament=robot.team.league.tournament, robot=robot)
    assert "match_id" not in _latest(module, CREATE)["involves"]


def _detaching_a_module_still_involves_the_team_it_left():
    robot = isf.RobotFactory()
    module = sf.ModuleFactory(tournament=robot.team.league.tournament, robot=robot)
    module.robot = None
    module.save()
    involves = _latest(module, UPDATE)["involves"]
    assert involves["team_ids"] == [robot.team_id]
    assert involves["league_ids"] == [robot.team.league_id]


# --- Filtering for a game or a team: involvement always wins -------------------------------


def _filtering_for_the_match_shows_robot_module_and_inspection_lines(playing_match):
    home, away = playing_match.home_team, playing_match.away_team
    tournament = home.league.tournament
    with audit_context(additional_data=_game_marker(playing_match)):
        robot = isf.RobotFactory(team=home, number=next(_numbers))
        inspection = isf.InspectionFactory(robot=robot, inspection_date=tournament.start_date)
        module = sf.ModuleFactory(tournament=tournament, robot=robot)
    unrelated = isf.RobotFactory(team=away, number=next(_numbers))  # setup page, no game context

    def shown(obj, **flt):
        kept = ActivityFilter(categories=("access",), **flt).entries(tournament)
        return kept.filter(pk__in=_entries(obj).values("pk")).exists()

    for obj in (robot, inspection, module):
        assert shown(obj, match=playing_match.code)
        assert shown(obj, teams=(home.pk,), match=playing_match.code)
        assert shown(obj, teams=(home.pk,))
    # Categories differ (gameplay vs setup) and none of them hides a line.
    assert {_latest(o, CREATE)["category"] for o in (robot, inspection, module)} == {
        "gameplay",
        "setup",
    }
    # A line from outside the game still shows for its team, not for the match.
    assert shown(unrelated, teams=(away.pk,))
    assert not shown(unrelated, match=playing_match.code)


def test_context_only_changes_the_category_of_contextual_models():
    from core.activity.tags import classify

    assert classify("inspection.Robot", CREATE, {}, context="gameplay")[0] == "gameplay"
    assert classify("inspection.Robot", CREATE, {})[0] == "setup"
    assert classify("soccer.Module", CREATE, {}, context="gameplay")[0] == "setup"
    assert classify("soccer.MatchCapabilityToken", CREATE, {}, context="setup")[0] == "access"


def test_bad_context_markers_are_refused():
    for marker in ({"context": "access"}, {"context_match": {"id": "1", "code": "M1"}}):
        with pytest.raises(ValueError), audit_context(additional_data=marker):
            pass


def test_robots_inspections_and_modules_are_tagged_by_the_game_around_them(playing_match):
    _a_robot_is_setup_unless_written_from_a_game(playing_match)
    _an_inspection_on_a_tournament_day_is_gameplay(playing_match)
    _an_inspection_outside_the_event_days_is_setup(playing_match)
    _an_inspection_in_the_game_context_involves_the_match(playing_match)
    _a_module_assigned_while_the_match_runs_involves_the_match(playing_match)
    _filtering_for_the_match_shows_robot_module_and_inspection_lines(playing_match)
    _a_module_assigned_outside_a_match_does_not(playing_match)


def test_a_module_is_setup_and_detaching_it_still_involves_its_team():
    _a_module_is_setup_and_carries_its_team()
    _detaching_a_module_still_involves_the_team_it_left()
