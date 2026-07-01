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
from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory, ModuleFactory, RobotFactory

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


def test_match_detail_has_empty_module_macs_when_none_assigned(client):
    _match, raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    body = resp.json()
    # The keys are always present so the referee app can parse them
    # unconditionally; no assigned modules means empty lists.
    assert body["home_module_macs"] == []
    assert body["away_module_macs"] == []


def test_match_detail_returns_assigned_module_macs_ordered_by_robot(client):
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league, name="Alpha")
    away = TeamFactory(league=league, name="Beta")
    match = MatchFactory(stage=stage, home_team=home, away_team=away)

    # Two home robots, created out of number order so the test proves the
    # payload sorts by robot.number rather than insertion/pk order.
    home_r2 = RobotFactory(team=home, number=2)
    home_r1 = RobotFactory(team=home, number=1)
    ModuleFactory(tournament=tournament, robot=home_r2, mac_address="22:22:22:22:22:22")
    ModuleFactory(tournament=tournament, robot=home_r1, mac_address="11:11:11:11:11:11")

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
    assert body["away_module_macs"] == ["AA:BB:CC:DD:EE:FF"]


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
