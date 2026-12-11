"""Helpers shared between tests, moved out of ``test_outgoing_mails``."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from core.tests.notification_planner_helpers import raw, set_rule
from soccer.models import Match
from soccer.tests.factories import FieldFactory, MatchFactory
from tests.helpers import make_caller


@pytest.fixture
def world(client):
    now = timezone.now().replace(microsecond=0)
    today = now.date()
    tournament = TournamentFactory(
        timezone="UTC", start_date=today - dt.timedelta(1), end_date=today + dt.timedelta(1)
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=30)
    set_rule(tournament, "match", [15])
    league = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    stage = StageFactory(league=league, status="open")
    home = TeamFactory(league=league, name="Home FC")
    away = TeamFactory(league=league, name="Away")
    for email in ("h1@example.test", "h2@example.test"):
        home.contacts.create(email=email, kind="mentor")
        optins.record_optin(tournament, email, source="host")
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        scheduled_start=now + dt.timedelta(hours=2),
        field=FieldFactory(tournament=tournament),
    )
    host = make_caller("host", tournament)
    client.force_login(host)
    w = SimpleNamespace(
        client=client,
        now=now,
        tournament=tournament,
        league=league,
        home=home,
        away=away,
        match=match,
        host=host,
        url=reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug}),
        act=reverse("tournament:mail_outgoing_action", kwargs={"slug": tournament.slug}),
    )
    return w


def hold_a_change(w):
    plan_tournament(w.tournament, w.now - dt.timedelta(minutes=10))
    raw(Match.objects.filter(pk=w.match.pk)).update(scheduled_start=w.now + dt.timedelta(hours=3))
    plan_tournament(w.tournament, w.now - dt.timedelta(minutes=5))
