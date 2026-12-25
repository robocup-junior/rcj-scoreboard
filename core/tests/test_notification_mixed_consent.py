"""Queued combined notices retain only the still-enabled message content."""

import pytest
from django.core import mail

from core.models import OutboundEmail
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.tests.notification_consent_helpers import _at, _world
from tests.helpers import change, url

pytestmark = pytest.mark.django_db


# What stays enabled, and who switches the rest off.
@pytest.mark.parametrize(
    ("remaining", "disabled_by"),
    [
        (("change",), "recipient"),
        ((), "recipient"),
        ((), "tournament"),
        (("reminder",), "tournament"),
        (("reminder",), "recipient"),
    ],
)
def test_queued_mixed_mail_keeps_only_enabled_content(
    client, monkeypatch, settings, remaining, disabled_by
):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    world = _world(monkeypatch)
    plan_tournament(world.tournament, _at(8))
    change(world.match, scheduled_start=_at(15))
    now = _at(14, 30)
    plan_tournament(world.tournament, now)
    delivery = OutboundEmail.objects.get(tournament=world.tournament, to_email=world.email)
    assert delivery.types == ["reminder", "change"]
    if disabled_by == "recipient":
        choices = {
            key: "on"
            for kind, key in (("reminder", "reminders"), ("change", "changes"))
            if kind in remaining
        }
        response = client.post(url("core:notify_manage", token=world.optin.manage_token), choices)
        assert response.status_code == 200
    else:
        change(
            world.conf,
            reminders_enabled="reminder" in remaining,
            changes_enabled="change" in remaining,
        )

    result = outbox.drain(now)

    delivery.refresh_from_db()
    if not remaining:
        assert result.dropped == 1 and delivery.status == "dropped"
        assert not mail.outbox
        return
    assert result.sent == 1 and delivery.types == list(remaining)
    assert delivery.kind == remaining[0]
    assert delivery.subject.startswith(
        "Reminder:" if "reminder" in remaining else "Schedule change"
    )
    assert len(delivery.lines) == len(remaining)
    assert ("14:00" in mail.outbox[0].body) is ("change" in remaining)
    assert "15:00" in mail.outbox[0].body
