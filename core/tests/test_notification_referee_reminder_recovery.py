"""A restored assignment can recover an automatically dropped unsent reminder."""

import datetime as dt
import smtplib
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin as optins
from core.notifications.audience import audience
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from core.tests.notification_review_helpers import at
from soccer.models import MatchReferee
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db
EMAIL = "referee@example.test"


def _assign(client, world):
    url = reverse(
        "soccer:match_referee_assign",
        kwargs={"slug": world.tournament.slug, "number": world.match.number},
    )
    assert client.post(url, {"referee": world.referee.pk, "role": "main"}).status_code == 302
    return MatchReferee.objects.get(match=world.match, referee=world.referee)


@pytest.fixture
def world(client, monkeypatch, settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    settings.MAIL_TEST_MODE = False
    clock = SimpleNamespace(now=at(8))
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    tournament = TournamentFactory(timezone="UTC", start_date=at(0).date(), end_date=at(0).date())
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    league = LeagueFactory(tournament=tournament)
    match = MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        field=FieldFactory(tournament=tournament),
        scheduled_start=at(14),
    )
    referee = RefereeFactory(
        tournament=tournament, person__email=EMAIL, person__user=None, active=True
    )
    optins.record_optin(tournament, EMAIL, source="self", reminders=True, changes=False)
    client.force_login(make_caller("host", tournament))
    world = SimpleNamespace(tournament=tournament, match=match, referee=referee, clock=clock)
    world.assignment = _assign(client, world)
    plan_tournament(tournament, clock.now)
    return world


@pytest.mark.parametrize(
    ("outcome", "delay"),
    [
        ("automatic_drop", "base_url"),
        ("automatic_drop", "smtp"),
        ("dont_send", "base_url"),
        ("sent", "none"),
    ],
)
def test_same_referee_assignment_recovers_only_automatically_dropped_unsent_reminder(
    client, world, monkeypatch, settings, outcome, delay
):
    world.clock.now = at(13, 48)
    if delay == "base_url":
        settings.PUBLIC_BASE_URL = ""
        assert run_pass(world.clock.now).drain.blocked == "no PUBLIC_BASE_URL"
        settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    elif delay == "smtp":

        def unavailable(self, *args, **kwargs):
            raise smtplib.SMTPException("delivery unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(EmailMultiAlternatives, "send", unavailable)
            assert run_pass(world.clock.now).drain.retried == 1
    else:
        assert run_pass(world.clock.now).drain.sent == 1
    original = OutboundEmail.objects.get(to_email=EMAIL, kind="reminder")
    original_key = original.dedupe_key
    assert original.item_key == f"soccer.assign:{world.match.pk}:{world.referee.pk}"
    assert original_key.endswith(":m12")
    if outcome == "dont_send":
        action = reverse("tournament:mail_outgoing_action", kwargs={"slug": world.tournament.slug})
        assert (
            client.post(action, {"row": f"mail-{original.pk}", "do": "dont_send"}).status_code
            == 302
        )
    preserved = OutboundEmail.objects.values().get(pk=original.pk)
    before_sent = len(mail.outbox)
    world.clock.now = at(13, 49)
    remove = reverse(
        "soccer:match_referee_remove",
        kwargs={
            "slug": world.tournament.slug,
            "number": world.match.number,
            "mr_pk": world.assignment.pk,
        },
    )
    assert client.post(remove).status_code == 302
    assert not MatchReferee.objects.filter(pk=world.assignment.pk).exists()
    assert EMAIL in audience(world.tournament)
    if delay == "smtp":
        world.clock.now = at(13, 50)
    assert run_pass(world.clock.now).drain.sent == 0
    original.refresh_from_db()
    if outcome == "automatic_drop":
        assert original.status == "dropped"
        assert original.reason == "The reminder's item is no longer on the schedule."
    world.clock.now += dt.timedelta(minutes=1)
    replacement_assignment = _assign(client, world)
    assert replacement_assignment.pk != world.assignment.pk

    resumed = run_pass(world.clock.now)

    assert not resumed.error
    if outcome == "automatic_drop":
        assert resumed.drain.sent == 1 and len(mail.outbox) == 1
        sent = OutboundEmail.objects.get(to_email=EMAIL, kind="reminder", status="sent")
        assert sent.dedupe_key == original_key and sent.pk != original.pk
        assert "Refereeing" in mail.outbox[0].body and "14:00" in mail.outbox[0].body
    else:
        assert resumed.drain.sent == 0 and len(mail.outbox) == before_sent
        assert OutboundEmail.objects.values().get(pk=original.pk) == preserved
    world.clock.now += dt.timedelta(minutes=1)
    assert run_pass(world.clock.now).drain.sent == 0
