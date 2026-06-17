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
from soccer.models import MatchCapabilityToken
from soccer.tests.factories import MatchFactory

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


def test_match_detail_without_token_is_401(client):
    _match, _raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"))
    assert resp.status_code == 401
    assert resp.json()["reason"] == "unauthorized"
