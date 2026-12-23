"""Archived tournaments retain sent mail without forecasting unsendable notifications."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, NotificationSettings, NotifiedItemState, OutboundEmail
from core.notifications import optin, outbox
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client, settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    now = timezone.now()
    tournament = TournamentFactory(
        timezone="UTC", start_date=now.date(), end_date=(now + dt.timedelta(days=1)).date()
    )
    conf = NotificationSettings.objects.create(tournament=tournament, enabled=True)
    league = LeagueFactory(tournament=tournament)
    home = TeamFactory(league=league)
    home.contacts.create(email="mentor@example.test", kind="mentor")
    consent, _ = optin.record_optin(tournament, "mentor@example.test", source="host")
    match = MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=home,
        away_team=TeamFactory(league=league, name="Future Rival"),
        field=FieldFactory(tournament=tournament),
        scheduled_start=now + dt.timedelta(hours=2),
    )
    history = optin.queue_welcome(consent)
    assert outbox.drain().sent == 1
    history.refresh_from_db()
    assert history.status == "sent" and history.sent_at
    history_before = OutboundEmail.objects.filter(pk=history.pk).values().get()
    plan_tournament(tournament, now)
    assert NotifiedItemState.objects.filter(tournament=tournament).count() == 1
    client.force_login(make_caller("host", tournament))
    response = client.post(
        reverse("tournament:archive", kwargs={"slug": tournament.slug}), {"archive": "1"}
    )
    assert response.status_code == 302
    tournament.refresh_from_db()
    conf.refresh_from_db()
    assert tournament.is_archived
    assert conf.enabled and NotificationOptIn.objects.get(pk=consent.pk).active
    assert OutboundEmail.objects.filter(pk=history.pk).values().get() == history_before
    # The site switch archive_deletes_data is off: archiving keeps the planner bookkeeping.
    assert NotifiedItemState.objects.filter(tournament=tournament).count() == 1
    return SimpleNamespace(
        now=now,
        tournament=tournament,
        conf=conf,
        match=match,
        history=history,
        history_before=history_before,
        client=client,
    )


def test_archive_blocks_forecasts_and_keeps_sent_history_on_every_surface(world):
    """An archived tournament: dry-run plans, the outgoing page and the lookup show only what was
    sent (slow: a sent welcome, a planned pass and the archive itself); the live forecasts are
    test_outgoing_mails' and test_notification_command_preview's."""
    for imminent in (False, True):
        when = world.match.scheduled_start - dt.timedelta(minutes=12) if imminent else world.now
        states_before = list(NotifiedItemState.objects.filter(tournament=world.tournament).values())
        plans = plan_tournament(world.tournament, when, dry_run=True, conf=world.conf)
        due = [message for plan in plans for message in plan.deliveries]
        future = [entry for plan in plans for entry in plan.upcoming]
        assert (
            list(NotifiedItemState.objects.filter(tournament=world.tournament).values())
            == states_before
        )
        assert (
            OutboundEmail.objects.filter(pk=world.history.pk).values().get() == world.history_before
        )
        assert OutboundEmail.objects.count() == 1
        assert not due and not future, (
            f"archived preview has {len(due)} due and {len(future)} upcoming"
        )
        assert plans == []

    url = reverse("tournament:mail_outgoing", kwargs={"slug": world.tournament.slug})
    response = world.client.get(url, {"earlier": "1"})
    assert response.status_code == 200
    assert [row.pk for row in response.context["past"]] == [world.history.pk]
    assert world.history.subject.encode() in response.content
    assert response.context["future"] == []
    assert b"reminder 15 min before" not in response.content

    url = reverse("tournament:notification_lookup", kwargs={"slug": world.tournament.slug})
    response = world.client.get(url, {"email": "mentor@example.test"})
    assert response.status_code == 200
    assert [message.pk for message in response.context["deliveries"]] == [world.history.pk]
    assert world.history.subject.encode() in response.content
    assert response.context["rows"] == []
    assert b"reminder due at" not in response.content
    assert OutboundEmail.objects.filter(pk=world.history.pk).values().get() == world.history_before
