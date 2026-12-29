import datetime as dt

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from inspection.models import Inspection
from inspection.service import tournament_today
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.tests.factories import MatchFactory, ModuleFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.world import module_world

pytestmark = pytest.mark.django_db

PASS, CONDITIONAL, FAIL = (
    Inspection.Result.PASS,
    Inspection.Result.CONDITIONAL,
    Inspection.Result.FAIL,
)


def _build_stage():
    league = LeagueFactory(tournament=TournamentFactory(timezone="Europe/Bratislava"))
    return StageFactory(league=league)


stage = module_world(_build_stage)


def _fresh(stage):
    """A stage of a new league in the same tournament (a league has one inspection profile)."""
    return StageFactory(league=LeagueFactory(tournament=stage.league.tournament))


@pytest.fixture
def get_detail(client):
    def get(match):
        _token, raw, _ = mint_scorer_token(match)
        resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
        assert resp.status_code == 200
        return resp.json()

    return get


def _match(stage, home="Alpha", away="Beta"):
    league = stage.league
    return MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name=home) if home else None,
        away_team=TeamFactory(league=league, name=away),
    )


def row(robot, status, note="", league=None):
    """A per-robot inspection row as the payload spells it (daily mode, the default). A robot with
    a record (``league`` given) shows the checklist version that record was asked on."""
    needs = {"missing": ["inspection_today"], "failed": ["failed"], "conditional": ["conditions"]}
    return {
        "robot": robot,
        "status": status,
        "note": note,
        "can_play": status == "ok",
        "needs": needs.get(status, []),
        "pregame_inspected": None,
        "checklist": {"name": f"{league.name} checklist", "version": 1} if league else None,
    }


def test_timing_follows_the_schedule_template(stage, get_detail):
    template = stage.league.tournament.schedule_template
    template.default_match_duration = dt.timedelta(minutes=30)
    template.default_period_duration = dt.timedelta(minutes=12)
    template.default_half_time_duration = dt.timedelta(minutes=6)
    template.save()
    body = get_detail(_match(stage))
    assert (
        body["duration_seconds"],
        body["slot_duration_seconds"],
        body["period_duration_seconds"],
        body["half_time_duration_seconds"],
        body["play_duration_seconds"],
    ) == (1800, 1800, 720, 360, 1440)


def test_short_match_override_keeps_the_live_clock_inside_its_slot(stage, get_detail):
    match = _match(stage)
    match.duration = dt.timedelta(minutes=17)
    match.save()
    body = get_detail(match)
    assert (
        body["slot_duration_seconds"],
        body["period_duration_seconds"],
        body["half_time_duration_seconds"],
        body["play_duration_seconds"],
    ) == (1020, 510, 0, 1020)


def test_module_macs_are_indexed_by_fielded_robot_number(stage, get_detail):
    stage = _fresh(stage)
    LeagueInspectionFactory(league=stage.league, robots_per_team=3)
    match = _match(stage)
    tournament = stage.league.tournament
    RobotFactory(team=match.home_team, number=1)
    home_r2 = RobotFactory(team=match.home_team, number=2)
    ModuleFactory(tournament=tournament, robot=home_r2, mac_address="AA:AA:AA:AA:AA:AA")
    surplus = RobotFactory(team=match.home_team, number=4)
    ModuleFactory(tournament=tournament, robot=surplus, mac_address="DE:AD:BE:EF:00:02")
    # Created out of number order: the payload follows robot.number, not pk.
    away_r2 = RobotFactory(team=match.away_team, number=2)
    ModuleFactory(tournament=tournament, robot=away_r2, mac_address="22:22:22:22:22:22")
    away_r1 = RobotFactory(team=match.away_team, number=1)
    ModuleFactory(tournament=tournament, robot=away_r1, mac_address="11:11:11:11:11:11")
    ModuleFactory(tournament=tournament, robot=None, mac_address="99:99:99:99:99:99")

    body = get_detail(match)
    assert body["home_module_macs"] == ["", "AA:AA:AA:AA:AA:AA", ""]
    assert body["away_module_macs"] == ["11:11:11:11:11:11", "22:22:22:22:22:22", ""]


# clause: IN-088


def test_unresolved_side_reports_the_empty_shape(stage, get_detail):
    stage = _fresh(stage)
    LeagueInspectionFactory(league=stage.league, robots_per_team=1)
    match = _match(stage, home=None)
    robot = RobotFactory(team=match.away_team, number=1)
    InspectionFactory(robot=robot, inspection_date=tournament_today(stage.league.tournament))
    body = get_detail(match)
    assert body["home_team"] is None
    assert body["home_module_macs"] == []
    assert body["home_inspection_status"] == "missing"
    assert body["home_inspection_notes"] == []
    assert body["home_inspection_robots"] == []
    assert body["away_inspection_status"] == "ok"
    assert body["away_inspection_robots"] == [row(1, "ok", "", stage.league)]
