"""Functional regressions for notification review findings, with passing controls."""

from types import SimpleNamespace

import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    OutboundEmail,
    ReminderRule,
    TeamFollow,
)
from core.notifications.planner import plan_tournament
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

BASE_URL = "https://scoreboard.example.test"


@pytest.mark.parametrize("saved_settings", [False, True], ids=["first-save", "existing-row"])
@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_enabling_previews_the_reminder_that_the_saved_settings_make_due(
    schedule, client, monkeypatch, saved_settings
):
    """The first save and an existing disabled row must have the same confirmation."""
    from core.notifications import preview as previews

    tournament = schedule.tournament
    if saved_settings:
        NotificationSettings.objects.create(tournament=tournament, enabled=False)
    assert ReminderRule.objects.filter(tournament=tournament).exists() == saved_settings
    client.force_login(make_caller("host", tournament))
    # Keep the auth/session clock real; only this preview's clock is fixed.
    monkeypatch.setattr(previews, "timezone", SimpleNamespace(now=lambda: at(13, 50)))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {"enabled": "on", "reminders_enabled": "on", "batch_minutes": "10"}
    first = client.post(url, form)
    assert first.status_code == 200
    assert first.context["counts"]["addresses"] == 1
    advertised = len(first.context["ahead"].due_now)
    assert first.context["ahead"].queued_count == 1
    assert first.context["ahead"].first_when == at(13, 55)
    assert ReminderRule.objects.filter(tournament=tournament).exists() == saved_settings
    assert not NotificationSettings.objects.filter(tournament=tournament, enabled=True).exists()

    # A welcome-only confirmation must not authorize the newly due reminder.
    second = client.post(url, {**form, "confirm_enable": "1"})
    welcome_only_status = second.status_code
    if second.status_code == 200:
        assert len(second.context["ahead"].due_now) == 1
        final = client.post(url, {**form, "confirm_enable": "1", "confirm_due": "1"})
        assert final.status_code == 302
    else:
        assert second.status_code == 302
    assert NotificationSettings.objects.get(tournament=tournament).enabled
    plan_tournament(tournament, at(13, 50))
    assert OutboundEmail.objects.filter(tournament=tournament, kind="reminder").count() == 1
    assert advertised == 1, (
        f"preview advertised {advertised} reminders; post-save planner queued one; "
        f"welcome-only confirmation returned {welcome_only_status}"
    )
    assert b'id="due-now"' in first.content
    assert b"No reminder will be queued" not in first.content
    assert welcome_only_status == 200


@pytest.mark.parametrize("switch", ["public_follows", "reminders", "all_notifications"])
@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_enabling_follow_mail_previews_the_candidate_audience(
    schedule, client, monkeypatch, switch
):
    """Enabling follows must preview just as enabling reminders for existing follows does."""
    from core.notifications import preview as previews

    tournament = schedule.tournament
    # This regression is about a retained public follow, with no contact reminder due.
    contact = NotificationOptIn.objects.get(tournament=tournament)
    contact.reminders = False
    contact.save(update_fields=["reminders"])
    NotificationSettings.objects.create(
        tournament=tournament,
        enabled=switch != "all_notifications",
        public_follow_enabled=switch != "public_follows",
        reminders_enabled=switch != "reminders",
    )
    TeamFollow.objects.create(
        tournament=tournament,
        team=schedule.match.home_team,
        email="visitor@example.test",
        confirmed_at=at(8),
    )
    client.force_login(make_caller("host", tournament))
    monkeypatch.setattr(previews, "timezone", SimpleNamespace(now=lambda: at(13, 48)))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {
        "enabled": "on",
        "reminders_enabled": "on",
        "changes_enabled": "on",
        "public_follow_enabled": "on",
        "batch_minutes": "10",
    }
    first = client.post(url, form)
    assert first.status_code in (200, 302)
    advertised = len(first.context["ahead"].due_now) if first.status_code == 200 else 0
    if switch == "all_notifications":
        assert first.context["counts"]["addresses"] == 2
        assert first.context["counts"]["followers"] == 1
        assert first.context["counts"]["welcomes"] == 1
    if first.status_code == 200:
        final = client.post(url, {**form, "confirm_due": "1", "confirm_enable": "2"})
        assert final.status_code == 302
    conf = NotificationSettings.objects.get(tournament=tournament)
    assert conf.public_follow_enabled and conf.reminders_enabled
    plan_tournament(tournament, at(13, 48))
    assert (
        OutboundEmail.objects.filter(
            tournament=tournament, to_email="visitor@example.test", kind="reminder"
        ).count()
        == 1
    )
    assert first.status_code == 200, (
        f"settings saved without due-now confirmation (HTTP {first.status_code}); "
        "next planner pass queued one visitor reminder"
    )
    assert advertised == 1
    assert b'id="due-now"' in first.content
