"""An unsent reminder can recover from a move and revert without undoing a user's stop."""

import smtplib

import pytest
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse

from core.models import NotificationOptIn, NotificationSettings, NotifiedItemState, OutboundEmail
from core.notifications import outbox
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule
from core.tests.test_notification_final_reminder import _queue_final_reminder
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _delivery_settings(settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    settings.MAIL_TEST_MODE = False


@pytest.mark.parametrize("outcome", ["automatic_drop", "dont_send", "already_sent"])
def test_return_to_original_start_retries_only_automatically_dropped_unsent_reminder(
    schedule, client, monkeypatch, outcome
):
    reminder, _ = _queue_final_reminder(schedule, client)
    if outcome == "already_sent":
        assert outbox.drain(at(13, 55)).sent == 1
    else:

        def unavailable(self, *args, **kwargs):
            raise smtplib.SMTPException("delivery unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(EmailMultiAlternatives, "send", unavailable)
            assert outbox.drain(at(13, 55)).retried == 1
        assert not mail.outbox
        if outcome == "dont_send":
            client.force_login(make_caller("host", schedule.tournament))
            action = reverse(
                "tournament:mail_outgoing_action", kwargs={"slug": schedule.tournament.slug}
            )
            assert (
                client.post(action, {"row": f"mail-{reminder.pk}", "do": "dont_send"}).status_code
                == 302
            )

    schedule.match.scheduled_start = at(15)
    schedule.match.save(update_fields=["scheduled_start"])
    result = run_pass(at(13, 57))
    assert not result.error and result.drain.sent == 0
    reminder.refresh_from_db()
    before = OutboundEmail.objects.values().get(pk=reminder.pk)
    if outcome == "automatic_drop":
        assert reminder.status == "dropped" and "start time has changed" in reminder.reason
    elif outcome == "dont_send":
        assert reminder.status == "dropped" and "Dropped by" in reminder.reason
    else:
        assert reminder.sent_at is not None and reminder.status == "sent"

    schedule.match.scheduled_start = at(14)
    schedule.match.save(update_fields=["scheduled_start"])
    restored = run_pass(at(13, 58))

    assert not restored.error
    assert restored.drain.sent == (1 if outcome == "automatic_drop" else 0)
    assert len(mail.outbox) == (0 if outcome == "dont_send" else 1)
    assert OutboundEmail.objects.values().get(pk=reminder.pk) == before
    if outcome == "automatic_drop":
        replacement = OutboundEmail.objects.exclude(pk=reminder.pk).get(kind="reminder")
        assert (
            replacement.status == "sent" and replacement.payload["expires_at"] == at(14).isoformat()
        )
        assert "14:00" in mail.outbox[0].body
    else:
        assert OutboundEmail.objects.count() == 1
    # A repeated pass does not send again.
    assert run_pass(at(13, 59)).drain.sent == 0


def test_dropping_old_start_keeps_reminder_points_already_planned_for_new_start(
    schedule, client, monkeypatch
):
    reminder, _ = _queue_final_reminder(schedule, client)

    def unavailable(self, *args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(EmailMultiAlternatives, "send", unavailable)
        assert outbox.drain(at(13, 55)).retried == 1
    schedule.match.scheduled_start = at(14, 10)
    schedule.match.save(update_fields=["scheduled_start"])

    result = run_pass(at(13, 57))

    assert not result.error and result.drain.dropped == 1 and result.drain.sent == 1
    reminder.refresh_from_db()
    assert reminder.status == "dropped"
    state = NotifiedItemState.objects.get(item_key=reminder.item_key)
    assert state.reminded_points == {"start": at(14, 10).isoformat(), "sent": ["m15"]}
    assert run_pass(at(13, 58)).drain.sent == 0
    assert len(mail.outbox) == 1


def test_reverted_unsent_final_reminder_does_not_repeat_an_earlier_delivered_point(
    schedule, client, monkeypatch
):
    NotificationSettings.objects.create(tournament=schedule.tournament, enabled=True)
    optin = NotificationOptIn.objects.get(tournament=schedule.tournament)
    manage = reverse("core:notify_manage", args=[optin.manage_token])
    assert client.post(manage, {"reminders": "on"}).status_code == 200
    plan_tournament(schedule.tournament, at(8))
    plan_tournament(schedule.tournament, at(13, 45))
    assert outbox.drain(at(13, 45)).sent == 1
    earlier = OutboundEmail.objects.values().get(kind="reminder")
    plan_tournament(schedule.tournament, at(13, 55))
    final = OutboundEmail.objects.get(kind="reminder", status="queued")

    def unavailable(self, *args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(EmailMultiAlternatives, "send", unavailable)
        assert outbox.drain(at(13, 55)).retried == 1
    schedule.match.scheduled_start = at(15)
    schedule.match.save(update_fields=["scheduled_start"])
    assert run_pass(at(13, 57)).drain.dropped == 1
    schedule.match.scheduled_start = at(14)
    schedule.match.save(update_fields=["scheduled_start"])

    result = run_pass(at(13, 58))

    assert not result.error and result.drain.sent == 1
    assert len(mail.outbox) == 2
    assert OutboundEmail.objects.filter(kind="reminder", status="sent").count() == 2
    assert OutboundEmail.objects.values().get(pk=earlier["id"]) == earlier
    final.refresh_from_db()
    assert final.status == "dropped"
    assert run_pass(at(13, 59)).drain.sent == 0
