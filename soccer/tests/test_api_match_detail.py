# soccer/tests/test_api_match_detail.py
import datetime as dt

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.inspection import tournament_today
from soccer.models import Inspection, Match, MatchCapabilityToken
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    MatchFactory,
    ModuleFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


def _token():
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Alpha"),
        away_team=TeamFactory(league=league, name="Beta"),
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(match=match, created_by=editor, ttl=dt.timedelta(hours=3))
    return match, raw


def test_match_detail_returns_config(client):
    match, raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["match_code"] == match.code
    assert body["home_team"] == "Alpha"
    assert body["away_team"] == "Beta"
    assert body["timezone"] == "Europe/Bratislava"
    assert isinstance(body["duration_seconds"], int)
    assert body["version"] == match.version
    # MatchFactory leaves venue and scheduled_start unset (None), and
    # status defaults to SCHEDULED — assert the serialised values match.
    assert body["venue"] is None
    assert body["scheduled_start"] is None
    assert body["status"] == Match.Status.SCHEDULED
    # This league has no inspection profile, so neither team can be inspected;
    # the keys are always present so the referee app parses them unconditionally.
    assert body["home_inspection_status"] == "missing"
    assert body["away_inspection_status"] == "missing"


def test_match_detail_has_empty_module_macs_when_none_assigned(client):
    _match, raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    body = resp.json()
    # The keys are always present so the referee app can parse them
    # unconditionally. This league has no inspection profile, so it has no
    # fielded robots and both sides are empty.
    assert body["home_module_macs"] == []
    assert body["away_module_macs"] == []


def test_match_detail_returns_module_macs_indexed_by_robot(client):
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(league=league, robots_per_team=2)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league, name="Alpha")
    away = TeamFactory(league=league, name="Beta")
    match = MatchFactory(stage=stage, home_team=home, away_team=away)

    # Two home robots, created out of number order so the test proves the
    # payload is keyed by robot.number rather than insertion/pk order.
    home_r2 = RobotFactory(team=home, number=2)
    home_r1 = RobotFactory(team=home, number=1)
    ModuleFactory(tournament=tournament, robot=home_r2, mac_address="22:22:22:22:22:22")
    ModuleFactory(tournament=tournament, robot=home_r1, mac_address="11:11:11:11:11:11")

    # Away fields only robot 1; robot 2's slot is padded with "" so the array
    # index stays aligned to the robot number (#70).
    away_r1 = RobotFactory(team=away, number=1)
    ModuleFactory(tournament=tournament, robot=away_r1, mac_address="AA:BB:CC:DD:EE:FF")

    # A module that belongs to the tournament but is unassigned (robot=None)
    # must NOT leak into either side's list.
    ModuleFactory(tournament=tournament, robot=None, mac_address="99:99:99:99:99:99")

    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(match=match, created_by=editor, ttl=dt.timedelta(hours=3))

    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    body = resp.json()
    assert body["home_module_macs"] == ["11:11:11:11:11:11", "22:22:22:22:22:22"]
    assert body["away_module_macs"] == ["AA:BB:CC:DD:EE:FF", ""]


def test_match_detail_pads_a_leading_gap_to_keep_robot_alignment(client):
    # Robot 1 has no comm module but robot 2 does: the array must be ["", MAC]
    # so the app puts robot 2's MAC into its own slot, not robot 1's (#70).
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(league=league, robots_per_team=2)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league, name="Alpha")
    match = MatchFactory(
        stage=stage, home_team=home, away_team=TeamFactory(league=league, name="Beta")
    )

    RobotFactory(team=home, number=1)  # fielded, but no module
    home_r2 = RobotFactory(team=home, number=2)
    ModuleFactory(tournament=tournament, robot=home_r2, mac_address="22:22:22:22:22:22")

    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(match=match, created_by=editor, ttl=dt.timedelta(hours=3))

    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert resp.json()["home_module_macs"] == ["", "22:22:22:22:22:22"]


def test_match_detail_excludes_non_comm_and_surplus_robot_modules(client):
    # Only fielded (number <= robots_per_team) communication modules may be
    # BLE-paired: a motor module and a module on a surplus robot must not leak
    # into the payload (#70).
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(league=league, robots_per_team=2)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league, name="Alpha")
    match = MatchFactory(
        stage=stage, home_team=home, away_team=TeamFactory(league=league, name="Beta")
    )

    home_r1 = RobotFactory(team=home, number=1)
    ModuleFactory(tournament=tournament, robot=home_r1, mac_address="11:11:11:11:11:11")
    # A non-comm module on the same fielded robot — must be excluded.
    ModuleFactory(
        tournament=tournament,
        robot=home_r1,
        module_type="motor",
        mac_address="DE:AD:BE:EF:00:01",
    )
    # A comm module on a surplus robot (number > robots_per_team) — excluded.
    surplus = RobotFactory(team=home, number=3)
    ModuleFactory(tournament=tournament, robot=surplus, mac_address="DE:AD:BE:EF:00:02")

    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(match=match, created_by=editor, ttl=dt.timedelta(hours=3))

    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    # Robot 1's comm module only; robot 2 padded; surplus + motor absent.
    assert resp.json()["home_module_macs"] == ["11:11:11:11:11:11", ""]


def _inspection_match(home_results, away_results, home_notes=None, away_notes=None):
    """Build a match whose two fielded-robot teams carry today's inspections.

    ``home_results``/``away_results`` are lists of ``Inspection.Result`` values
    (or ``None`` to leave that robot uninspected today), one per fielded robot;
    the profile's ``robots_per_team`` is sized to the longer list. Records are
    dated with :func:`tournament_today` so they land on the "current day" the
    payload reports. ``home_notes``/``away_notes`` optionally give each robot's
    inspection ``notes`` text (positional, parallel to the results; ``""`` or a
    short list leaves the remaining robots' notes blank). Returns
    ``(match, raw_token)``.
    """
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(
        league=league, robots_per_team=max(len(home_results), len(away_results))
    )
    stage = StageFactory(league=league)
    home = TeamFactory(league=league, name="Alpha")
    away = TeamFactory(league=league, name="Beta")
    match = MatchFactory(stage=stage, home_team=home, away_team=away)
    today = tournament_today(tournament)
    for team, results, notes in (
        (home, home_results, home_notes or []),
        (away, away_results, away_notes or []),
    ):
        for i, result in enumerate(results, start=1):
            robot = RobotFactory(team=team, number=i)
            if result is not None:
                note = notes[i - 1] if i - 1 < len(notes) else ""
                InspectionFactory(robot=robot, inspection_date=today, result=result, notes=note)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(match=match, created_by=editor, ttl=dt.timedelta(hours=3))
    return match, raw


def test_match_detail_inspection_status_ok_failed_and_missing(client):
    # Home: both fielded robots cleared today (PASS + CONDITIONAL) -> "ok".
    # Away: one fielded robot failed today -> "failed".
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS, Inspection.Result.CONDITIONAL],
        away_results=[Inspection.Result.PASS, Inspection.Result.FAIL],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_status"] == "ok"
    assert body["away_inspection_status"] == "failed"


def test_match_detail_inspection_status_missing_when_a_robot_uninspected(client):
    # A fielded robot with no record today keeps the team "missing" even though
    # its sibling passed.
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS, None],
        away_results=[Inspection.Result.PASS, Inspection.Result.PASS],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_status"] == "missing"
    assert body["away_inspection_status"] == "ok"


def test_match_detail_inspection_status_reflects_current_day_only(client):
    # A robot passed yesterday but has no record today: the payload tracks the
    # current competition day, so the team reads "missing", not "ok".
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS], away_results=[Inspection.Result.PASS]
    )
    match = Match.objects.get()
    home_robot = match.home_team.robots.get(number=1)
    today = tournament_today(match.stage.league.tournament)
    Inspection.objects.filter(robot=home_robot).update(inspection_date=today - dt.timedelta(days=1))
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_status"] == "missing"
    assert body["away_inspection_status"] == "ok"


def test_match_detail_inspection_status_missing_for_unresolved_side(client):
    # An unfilled placeholder side (home_team is None) has no robots to inspect;
    # the key is still present and reads "missing".
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(league=league, robots_per_team=1)
    stage = StageFactory(league=league)
    away = TeamFactory(league=league, name="Beta")
    away_robot = RobotFactory(team=away, number=1)
    match = MatchFactory(stage=stage, home_team=None, away_team=away)
    InspectionFactory(
        robot=away_robot,
        inspection_date=tournament_today(tournament),
        result=Inspection.Result.PASS,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(match=match, created_by=editor, ttl=dt.timedelta(hours=3))
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_team"] is None
    assert body["home_inspection_status"] == "missing"
    assert body["away_inspection_status"] == "ok"
    # The unresolved side has no robots, so its notes list is empty; the away
    # side passed with no note text, so it is empty too.
    assert body["home_inspection_notes"] == []
    assert body["away_inspection_notes"] == []
    assert body["home_inspection_robots"] == []
    assert body["away_inspection_robots"] == [{"robot": 1, "status": "ok", "note": ""}]


def test_match_detail_inspection_notes_returned_per_fielded_robot(client):
    # Each fielded robot with a non-empty note today contributes one entry,
    # ordered by robot number; the sibling side with no notes reports [].
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.CONDITIONAL, Inspection.Result.PASS],
        away_results=[Inspection.Result.PASS, Inspection.Result.PASS],
        home_notes=["battery low", "wheels re-seated"],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_notes"] == [
        {"robot": 1, "note": "battery low"},
        {"robot": 2, "note": "wheels re-seated"},
    ]
    assert body["away_inspection_notes"] == []


def test_match_detail_inspection_notes_skip_empty_and_uninspected_robots(client):
    # A blank note and an uninspected robot both contribute nothing; only the
    # fielded robot carrying real text shows up.
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.FAIL, Inspection.Result.PASS, None],
        away_results=[Inspection.Result.PASS],
        home_notes=["cracked chassis", "", ""],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_notes"] == [{"robot": 1, "note": "cracked chassis"}]
    assert body["away_inspection_notes"] == []


def test_match_detail_inspection_notes_reflect_current_day_only(client):
    # A note attached to yesterday's record must not leak into today's payload.
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS],
        away_results=[Inspection.Result.PASS],
        home_notes=["seen yesterday"],
    )
    match = Match.objects.get()
    home_robot = match.home_team.robots.get(number=1)
    today = tournament_today(match.stage.league.tournament)
    Inspection.objects.filter(robot=home_robot).update(inspection_date=today - dt.timedelta(days=1))
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_notes"] == []
    assert body["away_inspection_notes"] == []


def test_match_detail_inspection_notes_empty_without_profile(client):
    # A league with no inspection profile exposes the keys but never any notes.
    _match, raw = _token()
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_notes"] == []
    assert body["away_inspection_notes"] == []


def test_match_detail_inspection_robots_status_and_note_per_robot(client):
    # robots_per_team = max(2, 2) = 2 for the shared league.
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.CONDITIONAL, Inspection.Result.FAIL],
        away_results=[Inspection.Result.PASS, Inspection.Result.PASS],
        home_notes=["", "battery below spec"],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "failed", "note": "battery below spec"},
    ]
    assert body["away_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "ok", "note": ""},
    ]


def test_match_detail_inspection_robots_missing_covers_uninspected_and_unminted(client):
    # robots_per_team = max(2, 1) = 2. Home robot 2 exists but is uninspected;
    # away robot 2 was never minted. Both must read "missing".
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS, None],
        away_results=[Inspection.Result.PASS],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "missing", "note": ""},
    ]
    assert body["away_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "missing", "note": ""},
    ]


def test_match_detail_inspection_robots_reflect_current_day_only(client):
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS],
        away_results=[Inspection.Result.PASS],
        home_notes=["seen yesterday"],
    )
    match = Match.objects.get()
    home_robot = match.home_team.robots.get(number=1)
    today = tournament_today(match.stage.league.tournament)
    Inspection.objects.filter(robot=home_robot).update(inspection_date=today - dt.timedelta(days=1))
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == [{"robot": 1, "status": "missing", "note": ""}]
    assert body["away_inspection_robots"] == [{"robot": 1, "status": "ok", "note": ""}]


def test_match_detail_inspection_robots_empty_without_profile(client):
    _match, raw = _token()
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == []
    assert body["away_inspection_robots"] == []


def test_match_detail_without_token_is_401(client):
    _match, _raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"))
    assert resp.status_code == 401
    assert resp.json()["reason"] == "unauthorized"


def test_match_detail_rate_limited(client, monkeypatch):
    """When django-ratelimit marks the request as limited the view must
    return 429 with ``{"reason": "rate_limited"}``.

    The view reads ``getattr(request, "limited", False)``; we monkeypatch
    ``MatchDetailAPIView.get`` to inject ``request.limited = True`` before
    delegating to the real implementation so the 429 branch is exercised
    without burning through an actual rate-limit counter."""
    from soccer.api.views import MatchDetailAPIView

    original_get = MatchDetailAPIView.get

    def get_with_limited(self, request, *args, **kwargs):
        request.limited = True
        return original_get(self, request, *args, **kwargs)

    monkeypatch.setattr(MatchDetailAPIView, "get", get_with_limited)

    resp = client.get(reverse("soccer_api:match_detail"))
    assert resp.status_code == 429
    body = resp.json()
    assert body["ok"] is False
    assert body["reason"] == "rate_limited"
