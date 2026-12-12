"""Helpers shared between tests, moved out of ``test_notification_archive_retention``."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail, TeamFollow
from core.notifications import outbox
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from core.tests.notification_planner_helpers import set_rule


@pytest.fixture
def world(monkeypatch, settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = "https://archive.example.test"
    clock = SimpleNamespace(now=dt.datetime(2030, 3, 14, 8, tzinfo=dt.UTC))
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    tournament = TournamentFactory(
        timezone="UTC", start_date=clock.now.date(), end_date=dt.date(2030, 3, 16), is_public=True
    )
    NotificationSettings.objects.create(
        tournament=tournament, enabled=True, public_follow_enabled=True
    )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    set_rule(tournament, "match", [15])
    return SimpleNamespace(clock=clock, tournament=tournament, league=league, team=team)


def _request_follow(client, world, email, *, sent=True, confirm=False):
    url = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.team.pk,
        },
    )
    assert client.post(url, {"email": email}).status_code == 302
    subscription = TeamFollow.objects.get(team=world.team, email=email)
    confirmation = OutboundEmail.objects.get(to_email=email, kind="follow_confirm")
    if sent:
        assert outbox.drain().sent == 1
    if confirm:
        assert (
            client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code
            == 200
        )
    return confirmation
