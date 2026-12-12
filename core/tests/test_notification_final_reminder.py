"""A delayed final reminder must reach its recipient with current field details."""

import smtplib

import pytest
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.test import override_settings
from django.urls import reverse

from core.models import NotificationOptIn, NotificationSettings, NotifiedItemState, OutboundEmail
from core.notifications import outbox
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule
from core.tests.test_notification_delivery_consent import _world

pytestmark = pytest.mark.django_db
BASE_URL = "https://scoreboard.example.test"


@pytest.fixture(autouse=True)
def _delivery_settings(settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = BASE_URL
    settings.MAIL_TEST_MODE = False


def _queue_final_reminder(schedule, client):
    NotificationSettings.objects.create(tournament=schedule.tournament, enabled=True)
    optin = NotificationOptIn.objects.get(tournament=schedule.tournament)
    manage = reverse("core:notify_manage", args=[optin.manage_token])
    assert client.post(manage, {"reminders": "on"}).status_code == 200
    optin.refresh_from_db()
    assert optin.reminders and not optin.changes and optin.active
    plan_tournament(schedule.tournament, at(8))
    plan_tournament(schedule.tournament, at(13, 55))
    reminder = OutboundEmail.objects.get(kind="reminder")
    state = NotifiedItemState.objects.get(item_key=reminder.item_key)
    assert set(state.reminded_points["sent"]) == {"m15", "m10", "m5"}
    assert reminder.types == ["reminder"] and reminder.status == "queued"
    assert reminder.payload["expires_at"] == at(14).isoformat()
    return reminder, manage


@pytest.mark.parametrize("delay", ["base_url", "smtp"])
@pytest.mark.parametrize(
    "change", ["field", "unchanged", "cancelled", "expired", "optout", "reminders_off"]
)
def test_delayed_final_reminder_keeps_current_details_and_delivery_checks(
    schedule, client, monkeypatch, delay, change
):
    reminder, manage = _queue_final_reminder(schedule, client)
    if delay == "base_url":
        with override_settings(PUBLIC_BASE_URL=""):
            delayed = outbox.drain(at(13, 55))
        assert delayed.blocked == "no PUBLIC_BASE_URL"
        resume = at(13, 56)
    else:

        def unavailable(self, *args, **kwargs):
            raise smtplib.SMTPException("delivery unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(EmailMultiAlternatives, "send", unavailable)
            delayed = outbox.drain(at(13, 55))
        assert delayed.retried == 1
        resume = at(13, 57)
    reminder.refresh_from_db()
    assert reminder.status == "queued" and not mail.outbox
    if change in ("field", "optout", "reminders_off"):
        schedule.match.field = FieldFactory(tournament=schedule.tournament, name="Table 9")
        schedule.match.save(update_fields=["field"])
    elif change == "cancelled":
        schedule.match.status = "cancelled"
        schedule.match.save(update_fields=["status"])
    elif change == "expired":
        resume = at(14, 1)
    if change == "optout":
        assert client.post(manage, {"action": "optout"}).status_code == 200
    elif change == "reminders_off":
        conf = NotificationSettings.objects.get(tournament=schedule.tournament)
        conf.reminders_enabled = False
        conf.save(update_fields=["reminders_enabled"])

    result = run_pass(resume)

    assert not result.error
    reminder.refresh_from_db()
    if change in ("field", "unchanged"):
        assert result.drain.sent == 1 and len(mail.outbox) == 1
        assert OutboundEmail.objects.filter(kind="reminder", status="sent").count() == 1
        expected_field = "Table 9" if change == "field" else "Table 3"
        assert expected_field in mail.outbox[0].body
        if change == "field":
            assert "Table 3" not in mail.outbox[0].body
    else:
        assert reminder.status == "dropped" and result.drain.sent == 0
        assert not mail.outbox


def test_field_change_does_not_rewrite_an_already_sent_final_reminder(schedule, client):
    reminder, _ = _queue_final_reminder(schedule, client)
    assert outbox.drain(at(13, 55)).sent == 1
    before = OutboundEmail.objects.values().get(pk=reminder.pk)
    assert "Table 3" in mail.outbox[0].body
    schedule.match.field = FieldFactory(tournament=schedule.tournament, name="Table 9")
    schedule.match.save(update_fields=["field"])

    result = run_pass(at(13, 56))

    assert not result.error and result.drain.sent == 0
    assert len(mail.outbox) == 1 and OutboundEmail.objects.count() == 1
    assert OutboundEmail.objects.values().get(pk=reminder.pk) == before


def test_refreshing_a_mixed_reminder_keeps_its_original_change_baseline(monkeypatch):
    world = _world(monkeypatch)
    plan_tournament(world.tournament, at(8))
    world.match.scheduled_start = at(15)
    world.match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, at(14, 30))
    reminder = OutboundEmail.objects.get(kind="reminder")
    assert reminder.types == ["reminder", "change"]
    previous_field = world.match.field.name
    world.match.field = FieldFactory(tournament=world.tournament, name="Table updated")
    world.match.save(update_fields=["field"])

    result = outbox.drain(at(14, 31))

    reminder.refresh_from_db()
    assert result.sent == 1 and reminder.types == ["reminder", "change"]
    current, changed = reminder.payload["lines"]
    assert "Table updated" in current and previous_field not in current
    assert "14:00" in changed and "15:00" in changed and "Table updated" in changed
    assert changed.startswith("Changed since your last notice: ")
    assert reminder.payload["parts"][1]["change"]["lead"] == "Changed since your last notice"
    assert "Table updated" in mail.outbox[0].body
