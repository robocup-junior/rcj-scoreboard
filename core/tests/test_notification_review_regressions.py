"""Functional regressions for notification review findings, with passing controls."""

from types import SimpleNamespace

import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import (
    NotificationSettings,
    OutboundEmail,
    ReminderRule,
)
from core.notifications.planner import plan_tournament
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

BASE_URL = "https://scoreboard.example.test"


@pytest.mark.parametrize("saved_settings", [False])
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
