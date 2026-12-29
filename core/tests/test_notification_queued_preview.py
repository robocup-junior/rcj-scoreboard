"""Settings confirmations include queued mail newly released by the proposed settings."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin, outbox
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


@pytest.mark.parametrize("kind", ["welcome", "follow_confirm"])
def test_settings_confirm_other_queued_notifications_released_by_the_switch(
    client, monkeypatch, settings, kind
):
    from core.notifications import preview as previews

    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    tournament = TournamentFactory(is_public=True)
    conf = NotificationSettings.objects.create(
        tournament=tournament, enabled=True, public_follow_enabled=True
    )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    if kind == "welcome":
        team.contacts.create(email="contact@example.test", kind="mentor")
        consent, _ = optin.record_optin(tournament, "contact@example.test", source="host")
        # Welcome mail is queued only after the tournament first publishes something.
        MatchFactory(stage=StageFactory(league=league))
        queued = optin.queue_welcome(consent)
        assert queued is not None
        conf.enabled = False
    else:
        follow_url = reverse(
            "tournament:team_follow",
            kwargs={
                "slug": tournament.slug,
                "abbrev": league.abbrev,
                "team_pk": team.pk,
            },
        )
        assert client.post(follow_url, {"email": "visitor@example.test"}).status_code == 302
        queued = OutboundEmail.objects.get(tournament=tournament, kind=kind)
        conf.public_follow_enabled = False
    conf.save()
    client.force_login(make_caller("host", tournament))
    monkeypatch.setattr(previews, "timezone", SimpleNamespace(now=lambda: at(13, 46)))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {
        "enabled": "on",
        "public_follow_enabled": "on",
        "reminders_enabled": "on",
        "changes_enabled": "on",
        "batch_minutes": "10",
        "confirm_enable": "1",
    }

    first = client.post(url, form)

    assert first.status_code == 200
    assert [row.pk for row in first.context["ahead"].due_now] == [queued.pk]
    assert client.post(url, {**form, "confirm_due": "1"}).status_code == 302
    assert outbox.drain(at(13, 46)).sent == 1
    queued.refresh_from_db()
    assert queued.status == "sent"
