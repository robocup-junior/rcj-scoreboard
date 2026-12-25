"""A delayed final reminder must reach its recipient with current field details."""

import smtplib

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.test import override_settings

from core.models import NotificationOptIn, NotificationSettings, NotifiedItemState, OutboundEmail
from core.notifications import outbox
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory, TeamFactory
from core.tests.notification_consent_helpers import _world
from core.tests.notification_reminder_helpers import _queue_final_reminder
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule
from soccer.tests.factories import MatchFactory
from tests.helpers import change, url

pytestmark = pytest.mark.django_db
BASE_URL = "https://scoreboard.example.test"


@pytest.fixture(autouse=True)
def _delivery_settings(settings):
    settings.PUBLIC_BASE_URL = BASE_URL
    settings.MAIL_TEST_MODE = False


@pytest.mark.sweep
def test_delayed_final_reminders_keep_current_details_and_delivery_checks(
    schedule, client, monkeypatch
):
    """Four final reminders held back by a missing base URL and then an SMTP error, each with a
    different change while it waited (slow: four reminders planned and delivered)."""
    match = schedule.match
    NotificationSettings.objects.create(tournament=schedule.tournament, enabled=True)
    optin = NotificationOptIn.objects.get(tournament=schedule.tournament)
    manage = url("core:notify_manage", token=optin.manage_token)
    assert client.post(manage, {"reminders": "on"}).status_code == 200
    optin.refresh_from_db()
    assert optin.reminders and not optin.changes and optin.active
    change(match.away_team, name="Opp unchanged")
    matches = {"unchanged": match}
    for event, start in (("field", at(14)), ("cancelled", at(14)), ("expired", at(13, 58))):
        matches[event] = MatchFactory(
            stage=match.stage,
            home_team=match.home_team,
            away_team=TeamFactory(league=match.home_team.league, name=f"Opp {event}"),
            scheduled_start=start,
            field=match.field,
        )
    plan_tournament(schedule.tournament, at(8))
    plan_tournament(schedule.tournament, at(13, 55))
    reminders = {
        c: next(
            r for r in OutboundEmail.objects.filter(kind="reminder") if f"Opp {c}" in str(r.lines)
        )
        for c in matches
    }
    for event, reminder in reminders.items():
        state = NotifiedItemState.objects.get(item_key=reminder.item_key)
        assert set(state.reminded_points["sent"]) == {"m15", "m10", "m5"}, event
        assert reminder.types == ["reminder"] and reminder.status == "queued", event

    with override_settings(PUBLIC_BASE_URL=""):
        delayed = outbox.drain(at(13, 55))
    assert delayed.blocked == "no PUBLIC_BASE_URL"

    def unavailable(self, *args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(EmailMultiAlternatives, "send", unavailable)
        delayed = outbox.drain(at(13, 55))
    assert delayed.retried == len(matches)
    for reminder in reminders.values():
        reminder.refresh_from_db()
        assert reminder.status == "queued"
    assert not mail.outbox
    change(matches["field"], field=FieldFactory(tournament=schedule.tournament, name="Table 9"))
    change(matches["cancelled"], status="cancelled")

    result = run_pass(at(13, 59))

    assert not result.error
    assert result.drain.sent == 2 and len(mail.outbox) == 2
    for event, reminder in reminders.items():
        reminder.refresh_from_db()
        if event == "field":  # the planner's picture of the item follows the change
            fp = NotifiedItemState.objects.get(item_key=reminder.item_key).current_fp
            assert fp["field"] == "Table 9"
        messages = [m for m in mail.outbox if f"Opp {event}" in m.body]
        if event in ("field", "unchanged"):
            assert reminder.status == "sent" and len(messages) == 1, event
            expected, other = ("Table 9", "Table 3") if event == "field" else ("Table 3", "Table 9")
            assert expected in messages[0].body and other not in messages[0].body, event
        else:
            assert reminder.status == "dropped" and not messages, event

    # A later field change does not rewrite a final reminder that was already sent.
    before = OutboundEmail.objects.values().get(pk=reminders["unchanged"].pk)
    change(match, field=FieldFactory(tournament=schedule.tournament, name="Table 7"))
    result = run_pass(at(13, 59))
    assert not result.error and result.drain.sent == 0 and len(mail.outbox) == 2
    assert OutboundEmail.objects.values().get(pk=reminders["unchanged"].pk) == before


# A recipient's opt-out dropping queued mail is test_notification_delivery_consent's.
@pytest.mark.parametrize("cause", ["reminders_off"])
def test_a_delayed_final_reminder_is_dropped_when_consent_or_the_switch_goes(
    schedule, client, cause
):
    reminder, manage = _queue_final_reminder(schedule, client)
    with override_settings(PUBLIC_BASE_URL=""):
        delayed = outbox.drain(at(13, 55))
    assert delayed.blocked == "no PUBLIC_BASE_URL"
    if cause == "optout":
        assert client.post(manage, {"action": "optout"}).status_code == 200
    else:
        change(
            NotificationSettings.objects.get(tournament=schedule.tournament),
            reminders_enabled=False,
        )

    result = run_pass(at(13, 56))

    assert not result.error
    reminder.refresh_from_db()
    assert reminder.status == "dropped" and result.drain.sent == 0
    assert not mail.outbox


def test_refreshing_a_mixed_reminder_keeps_its_original_change_baseline(monkeypatch):
    world = _world(monkeypatch)
    plan_tournament(world.tournament, at(8))
    change(world.match, scheduled_start=at(15))
    plan_tournament(world.tournament, at(14, 30))
    reminder = OutboundEmail.objects.get(kind="reminder")
    assert reminder.types == ["reminder", "change"]
    previous_field = world.match.field.name
    change(world.match, field=FieldFactory(tournament=world.tournament, name="Table updated"))

    result = outbox.drain(at(14, 31))

    reminder.refresh_from_db()
    assert result.sent == 1 and reminder.types == ["reminder", "change"]
    current, changed = reminder.lines
    assert "Table updated" in current and previous_field not in current
    assert "14:00" in changed and "15:00" in changed and "Table updated" in changed
    assert changed.startswith("Changed since your last notice: ")
    assert reminder.payload["parts"][1]["change"]["lead"] == "Changed since your last notice"
    assert "Table updated" in mail.outbox[0].body


def test_a_change_taken_back_while_its_reminder_waits_is_left_out(monkeypatch):
    world = _world(monkeypatch)
    plan_tournament(world.tournament, at(8))
    field = world.match.field
    change(world.match, field=FieldFactory(tournament=world.tournament, name="Table updated"))
    plan_tournament(world.tournament, at(13, 30))
    reminder = OutboundEmail.objects.get(kind="reminder")
    assert reminder.types == ["reminder", "change"]
    change(world.match, field=field)

    assert outbox.drain(at(13, 31)).sent == 1

    reminder.refresh_from_db()
    assert reminder.types == ["reminder"]
    (line,) = reminder.lines
    assert field.name in line
