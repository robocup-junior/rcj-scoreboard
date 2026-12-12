"""Helpers shared between tests, moved out of ``test_notification_final_reminder``."""

from django.urls import reverse

from core.models import NotificationOptIn, NotificationSettings, NotifiedItemState, OutboundEmail
from core.notifications.planner import plan_tournament
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule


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
