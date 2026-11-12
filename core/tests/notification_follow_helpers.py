"""Regressions for one address following several teams and renewing a follow."""

import datetime as dt

import pytest
from django.urls import reverse

from core.models import OutboundEmail, TeamFollow
from core.notifications.planner import plan_tournament
from core.tests.factories import StageFactory, TeamFactory
from core.tests.test_notifications_follow import _clean as _clean
from core.tests.test_notifications_follow import world as world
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
