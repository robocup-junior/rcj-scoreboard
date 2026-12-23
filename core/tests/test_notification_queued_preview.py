"""Settings confirmations include queued mail newly released by the proposed settings."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.core import mail
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail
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


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


@pytest.mark.parametrize("case", ["reenable", "already_eligible", "cancelled", "opted_out"])
def test_settings_preview_counts_only_queued_mail_newly_eligible_after_save(
    client, monkeypatch, settings, case
):
    from core.notifications import preview as previews

    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    tournament = TournamentFactory(timezone="UTC", start_date=at(0).date(), end_date=at(0).date())
    conf = NotificationSettings.objects.create(tournament=tournament, enabled=True)
    league = LeagueFactory(tournament=tournament)
    home, away = TeamFactory(league=league), TeamFactory(league=league)
    home.contacts.create(email="mentor@example.test", kind="mentor")
    # No cancellation change notice should obscure this reminder-only confirmation.
    consent, _ = optin.record_optin(tournament, "mentor@example.test", source="host", changes=False)
    match = MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=home,
        away_team=away,
        field=FieldFactory(tournament=tournament),
        scheduled_start=at(14),
    )
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 45))
    reminder = OutboundEmail.objects.get(kind="reminder")
    assert reminder.send_after <= at(13, 46)
    assert reminder.payload["expires_at"] == at(14).isoformat()
    client.force_login(make_caller("host", tournament))
    # Keep the auth/session clock real; only the settings preview is imminent.
    monkeypatch.setattr(previews, "timezone", SimpleNamespace(now=lambda: at(13, 46)))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    enabled_form = {
        "enabled": "on",
        "reminders_enabled": "on",
        "changes_enabled": "on",
        "batch_minutes": "11",
    }
    if case != "already_eligible":
        disabled_form = {
            key: value for key, value in enabled_form.items() if key != "reminders_enabled"
        }
        disabled = client.post(url, disabled_form)
        assert disabled.status_code == 302
        conf.refresh_from_db()
        assert conf.enabled and not conf.reminders_enabled
    if case == "cancelled":
        match.status = "cancelled"
        match.save(update_fields=["status"])
    elif case == "opted_out":
        optin.opt_out(consent)

    original = OutboundEmail.objects.filter(pk=reminder.pk).values().get()
    assert original["status"] == "queued"
    candidate = NotificationSettings.objects.get(pk=conf.pk)
    candidate.reminders_enabled = True
    candidate.batch_minutes = 11
    with CaptureQueriesContext(connection) as queries:
        ahead = previews.preview(tournament, candidate, now=at(13, 46))
    writes = [
        query["sql"]
        for query in queries
        if query["sql"].lstrip().split(None, 1)[0].upper()
        in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"}
    ]
    assert not writes
    assert OutboundEmail.objects.filter(pk=reminder.pk).values().get() == original
    conf.refresh_from_db()
    assert conf.reminders_enabled == (case == "already_eligible")

    response = client.post(url, enabled_form)
    initial_status = response.status_code
    assert initial_status in (200, 302)
    if initial_status == 200:
        assert case == "reenable"
        assert [message.pk for message in response.context["ahead"].due_now] == [reminder.pk]
        assert reminder.subject.encode() in response.content and b'id="due-now"' in response.content
        conf.refresh_from_db()
        assert not conf.reminders_enabled
        confirmed = client.post(url, {**enabled_form, "confirm_due": "1"})
        assert confirmed.status_code == 302
    result = outbox.drain(at(13, 46))
    reminder.refresh_from_db()
    should_send = case in ("reenable", "already_eligible")
    assert reminder.status == ("sent" if should_send else "dropped")
    assert result.sent == int(should_send) and len(mail.outbox) == int(should_send)

    expected_due = int(case == "reenable")
    assert len(ahead.due_now) == expected_due, (
        f"preview counted {len(ahead.due_now)} newly eligible queued messages; "
        f"unconfirmed settings POST returned {initial_status}; "
        f"queued reminder finished {reminder.status}"
    )
    assert initial_status == (200 if case == "reenable" else 302)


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
