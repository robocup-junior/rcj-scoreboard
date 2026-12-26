"""A delayed final reminder must reach its recipient with current field details."""

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import override_settings

from core.models import NotificationSettings, OutboundEmail
from core.notifications import outbox
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory
from core.tests.notification_consent_helpers import _world
from core.tests.notification_reminder_helpers import _queue_final_reminder
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule

pytestmark = pytest.mark.django_db
BASE_URL = "https://scoreboard.example.test"


@pytest.fixture(autouse=True)
def _delivery_settings(settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = BASE_URL
    settings.MAIL_TEST_MODE = False


# A recipient's opt-out dropping queued mail is test_notification_delivery_consent's.
@pytest.mark.parametrize("change", ["reminders_off"])
def test_a_delayed_final_reminder_is_dropped_when_consent_or_the_switch_goes(
    schedule, client, change
):
    reminder, manage = _queue_final_reminder(schedule, client)
    with override_settings(PUBLIC_BASE_URL=""):
        delayed = outbox.drain(at(13, 55))
    assert delayed.blocked == "no PUBLIC_BASE_URL"
    if change == "optout":
        assert client.post(manage, {"action": "optout"}).status_code == 200
    else:
        conf = NotificationSettings.objects.get(tournament=schedule.tournament)
        conf.reminders_enabled = False
        conf.save(update_fields=["reminders_enabled"])

    result = run_pass(at(13, 56))

    assert not result.error
    reminder.refresh_from_db()
    assert reminder.status == "dropped" and result.drain.sent == 0
    assert not mail.outbox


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
