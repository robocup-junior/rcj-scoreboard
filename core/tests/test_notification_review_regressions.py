"""Functional regressions for notification review findings, with passing controls."""

import pytest
from django.core import mail
from django.test import override_settings

from core.models import (
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications import outbox
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
)
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule

pytestmark = pytest.mark.django_db

BASE_URL = "https://scoreboard.example.test"


@pytest.mark.parametrize("change", ["unchanged", "cancelled", "start", "field", "expired"])
@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_waiting_reminder_matches_the_schedule_after_the_next_pass(schedule, change):
    """A missing base URL leaves a real queued reminder for a later ordinary pass."""
    tournament, match = schedule.tournament, schedule.match
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 45))
    reminder = OutboundEmail.objects.get(kind="reminder")
    assert reminder.item_key and reminder.payload["expires_at"] == at(14).isoformat()
    with override_settings(PUBLIC_BASE_URL=""):
        blocked = outbox.drain(at(13, 45))
    reminder.refresh_from_db()
    assert blocked.blocked == "no PUBLIC_BASE_URL" and reminder.status == "queued"
    assert not mail.outbox

    if change == "cancelled":
        match.status = "cancelled"
        match.save(update_fields=["status"])
    elif change == "start":
        match.scheduled_start = at(15)
        match.save(update_fields=["scheduled_start"])
    elif change == "field":
        match.field = FieldFactory(tournament=tournament, name="Table 9")
        match.save(update_fields=["field"])

    result = run_pass(at(14, 1) if change == "expired" else at(13, 46))
    assert not result.error
    reminder.refresh_from_db()
    if change in ("cancelled", "start", "field"):
        observed = NotifiedItemState.objects.get(item_key=reminder.item_key).current_fp
        field = {"cancelled": "status", "start": "start", "field": "field"}[change]
        value = {"cancelled": "cancelled", "start": at(15).isoformat(), "field": "Table 9"}
        assert observed[field] == value[change]
    old_messages = [message for message in mail.outbox if message.subject == reminder.subject]
    expected = "sent" if change in ("unchanged", "field") else "dropped"
    assert reminder.status == expected, (
        f"old reminder status={reminder.status}; old message count={len(old_messages)}; "
        f"stored lines={reminder.payload['lines']}; "
        f"sent body={old_messages[0].body if old_messages else ''}"
    )
    if change in ("unchanged", "field"):
        assert len(old_messages) == 1
        assert ("Table 3" in old_messages[0].body) is (change == "unchanged")
        assert ("Table 9" in old_messages[0].body) is (change == "field")
    else:
        assert not old_messages
