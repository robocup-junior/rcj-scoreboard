"""Regressions for one address following several teams and renewing a follow."""

import datetime as dt

import pytest
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail, TeamFollow
from core.notifications.planner import plan_tournament
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


def confirm(client, world, team):
    url = reverse(
        "tournament:team_follow",
        kwargs={"slug": world.tournament.slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
    )
    assert client.post(url, {"email": "v@example.test"}).status_code == 302
    subscription = TeamFollow.objects.get(team=team)
    assert client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code == 200
    return subscription


def fixture_match(world, team, hour):
    return MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=team,
        away_team=TeamFactory(league=world.league),
        scheduled_start=at(hour),
    )


def two_follows(client, world):
    first = confirm(client, world, world.team)
    second_team = TeamFactory(league=world.league)
    second = confirm(client, world, second_team)
    fixture_match(world, world.team, 16)
    fixture_match(world, second_team, 14)
    plan_tournament(world.tournament, at(8))
    plan_tournament(world.tournament, at(13, 50))
    return first, second, OutboundEmail.objects.get(kind="reminder")


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    with override_settings(PUBLIC_BASE_URL="https://x.example.test"):
        yield


@pytest.fixture
def world():
    tournament = TournamentFactory(
        timezone="UTC",
        start_date=dt.date(2030, 3, 14),
        end_date=dt.date(2030, 3, 16),
        is_public=True,
    )
    NotificationSettings.objects.create(
        tournament=tournament, enabled=True, public_follow_enabled=True
    )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)

    class W:
        pass

    w = W()
    w.tournament, w.league, w.team = tournament, league, team
    w.url = reverse(
        "tournament:team_follow",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "team_pk": team.pk},
    )
    return w


def follow(client, w, email="v@example.test", **extra):
    return client.post(w.url, {"email": email}, **extra)
