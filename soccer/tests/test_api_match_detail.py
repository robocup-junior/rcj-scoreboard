import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from inspection.models import Inspection, LeagueInspection
from inspection.service import tournament_today
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory, ModuleFactory, report_match
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.audit_guard import unlogged_writes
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


def _inspected_match(stage, home_results, away_results, home_notes=()):
    """Fielded robots per side with today's results (``None`` = uninspected robot)."""
    robots = max(len(home_results), len(away_results))
    LeagueInspectionFactory(league=stage.league, robots_per_team=robots)
    match = _match(stage)
    today = tournament_today(stage.league.tournament)
    for team, results, notes in (
        (match.home_team, home_results, home_notes),
        (match.away_team, away_results, ()),
    ):
        for number, result in enumerate(results, start=1):
            robot = RobotFactory(team=team, number=number)
            if result is not None:
                note = notes[number - 1] if number <= len(notes) else ""
                InspectionFactory(robot=robot, inspection_date=today, result=result, notes=note)
    return match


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


@pytest.mark.sweep
def test_full_payload_without_inspection_profile(stage, get_detail):
    match = _match(stage)
    body = get_detail(match)
    assert body == {
        "ok": True,
        "match_code": match.code,
        "match_number": match.number,
        "home_team": "Alpha",
        "home_team_id": match.home_team_id,
        "home_team_notes": [],
        "home_module_macs": [],
        "home_inspection_status": "missing",
        "home_inspection_notes": [],
        "home_inspection_robots": [],
        "away_team": "Beta",
        "away_team_id": match.away_team_id,
        "away_team_notes": [],
        "away_module_macs": [],
        "away_inspection_status": "missing",
        "away_inspection_notes": [],
        "away_inspection_robots": [],
        "home_can_play": True,
        "away_can_play": True,
        "inspection_mode": None,
        "inspection_notices": [],
        "home_inspection_conditions": [],
        "away_inspection_conditions": [],
        "blocked": False,
        "block_message": "",
        "field": None,
        "venue": None,  # deprecated alias read by soccer-referee-app
        "scheduled_start": None,
        "duration_seconds": 2400,
        "slot_duration_seconds": 2400,
        "period_duration_seconds": 600,
        "half_time_duration_seconds": 300,
        "play_duration_seconds": 1200,
        "timezone": "Europe/Bratislava",
        "version": match.version,
        "status": Match.Status.SCHEDULED,
    }


@pytest.mark.sweep
def test_team_notes_follow_the_team_when_it_switches_sides(stage, get_detail):
    first = report_match(_match(stage), 1, 0, comment="Home broke a wheel.")
    first.note_reviews.create(
        team=first.home_team, reviewed_comment=first.comment, note="Check the wheel."
    )
    body = get_detail(MatchFactory(stage=stage, away_team=first.home_team))
    assert body["home_team_notes"] == []
    assert body["away_team_notes"] == ["Check the wheel."]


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


@pytest.mark.sweep
def test_inspection_status_per_team(stage, get_detail):
    for home_results, expected in (
        ([PASS, CONDITIONAL], "conditional"),
        ([PASS, FAIL], "failed"),
        ([PASS, None], "missing"),
    ):
        body = get_detail(_inspected_match(_fresh(stage), home_results, [PASS, PASS]))
        assert body["home_inspection_status"] == expected, home_results
        assert body["away_inspection_status"] == "ok"


@pytest.mark.sweep
def test_inspection_notes_and_robots_per_fielded_robot(stage, get_detail):
    stage = _fresh(stage)
    match = _inspected_match(
        stage,
        home_results=[CONDITIONAL, FAIL, PASS, None],
        away_results=[PASS],
        home_notes=["battery low", "battery below spec", ""],
    )
    body = get_detail(match)
    assert body["home_inspection_notes"] == [
        {"robot": 1, "note": "battery low"},
        {"robot": 2, "note": "battery below spec"},
    ]
    league = stage.league
    assert body["home_inspection_robots"] == [
        row(1, "conditional", "battery low", league),
        row(2, "failed", "battery below spec", league),
        row(3, "ok", "", league),
        row(4, "missing", ""),
    ]
    assert body["away_inspection_notes"] == []
    assert body["away_inspection_robots"] == [
        row(1, "ok", "", league),
        *(row(n, "missing") for n in (2, 3, 4)),
    ]


# clause: IN-088
@pytest.mark.sweep
def test_a_cleared_conditional_robot_reads_cleared_and_may_play(stage, get_detail):
    stage = _fresh(stage)
    match = _inspected_match(stage, [CONDITIONAL], [PASS])
    with unlogged_writes("test data: the committee cleared the Conditional"):
        Inspection.objects.filter(robot__team=match.home_team).update(
            cleared_at=timezone.now(), cleared_how="committee"
        )
    body = get_detail(match)
    (robot,) = body["home_inspection_robots"]
    assert (robot["status"], robot["can_play"], robot["needs"]) == ("cleared", True, [])
    # The team's status is unchanged: a cleared robot counts as ok for the match.
    assert body["home_inspection_status"] == "ok"


@pytest.mark.sweep
def test_inspection_fields_reflect_the_current_day_only(stage, get_detail):
    stage = _fresh(stage)
    match = _inspected_match(stage, [PASS], [PASS], home_notes=["seen yesterday"])
    yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
    with unlogged_writes("test data: an inspection from yesterday"):
        Inspection.objects.filter(robot__team=match.home_team).update(inspection_date=yesterday)
    body = get_detail(match)
    assert body["home_inspection_status"] == "missing"
    assert body["home_inspection_notes"] == []
    assert body["home_inspection_robots"] == [row(1, "missing", "", stage.league)]
    assert body["away_inspection_status"] == "ok"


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


@pytest.mark.sweep
def test_field_short_name_is_also_sent_as_legacy_venue_key(stage, get_detail):
    """soccer-referee-app still reads ``venue``; both keys carry the field's short name."""
    match = _match(stage)
    match.field = FieldFactory(tournament=stage.league.tournament, name="Field 3", short_name="F3")
    match.save(update_fields=["field"])
    body = get_detail(match)
    assert body["field"] == body["venue"] == "F3"


@pytest.mark.sweep
def test_robot_can_play_follows_the_missing_inspection_setting(stage, get_detail):
    for on_missing, expected in (("block", False), ("warn", True), ("ignore", True)):
        stage_n = _fresh(stage)
        match = _inspected_match(stage_n, [None], [PASS])
        setup = LeagueInspection.objects.get(league=stage_n.league)
        setup.on_missing = on_missing
        setup.save()
        body = get_detail(match)
        (robot,) = body["home_inspection_robots"]
        assert robot["can_play"] is expected, on_missing
        assert robot["status"] == "missing"
        assert body["home_can_play"] is expected
