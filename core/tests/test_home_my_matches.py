"""Home page 'Your upcoming matches' section (cross-tournament)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, UserFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _home():
    return reverse("core:home")


def _match_in(tournament, scheduled_start):
    """Build a scheduled Match inside the given tournament."""
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    return MatchFactory(stage=stage, scheduled_start=scheduled_start)


def test_section_hidden_for_user_without_referee_records(client):
    client.force_login(UserFactory())
    resp = client.get(_home())
    assert b"Your upcoming matches" not in resp.content


def test_section_shows_upcoming_across_tournaments(client):
    user = UserFactory()
    ref_a = RefereeFactory(user=user)
    ref_b = RefereeFactory(user=user)  # different tournament
    MatchRefereeFactory(
        referee=ref_a,
        match=_match_in(ref_a.tournament, datetime.datetime(2027, 2, 1, 9, tzinfo=TZ)),
    )
    MatchRefereeFactory(
        referee=ref_b,
        match=_match_in(ref_b.tournament, datetime.datetime(2027, 1, 1, 9, tzinfo=TZ)),
    )
    client.force_login(user)
    resp = client.get(_home())
    assert resp.status_code == 200
    assert b"Your upcoming matches" in resp.content


def test_section_hidden_when_referee_but_no_upcoming(client):
    user = UserFactory()
    RefereeFactory(user=user)  # linked, but no assignments
    client.force_login(user)
    resp = client.get(_home())
    assert b"Your upcoming matches" not in resp.content
