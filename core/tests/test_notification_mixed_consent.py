"""Queued combined notices retain only the still-enabled message content."""

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core.models import OutboundEmail
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.tests.notification_consent_helpers import _at, _world

pytestmark = pytest.mark.django_db


# One axis at a time from the baseline (reminder only, switched off by the recipient, current
# payload): what stays enabled, who switches the rest off, and a pre-"parts" stored payload.
@pytest.mark.parametrize(
    ("remaining", "disabled_by", "legacy_payload"),
    [
        (("reminder",), "recipient", False),
        (("reminder", "change"), "recipient", False),
        (("change",), "recipient", False),
        ((), "recipient", False),
        (("reminder",), "tournament", False),
        (("reminder",), "recipient", True),
    ],
)
def test_queued_mixed_mail_keeps_only_enabled_content(
    client, monkeypatch, settings, remaining, disabled_by, legacy_payload
):
    cache.clear()
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
    world = _world(monkeypatch)
    plan_tournament(world.tournament, _at(8))
    world.match.scheduled_start = _at(15)
    world.match.save(update_fields=["scheduled_start"])
    now = _at(14, 30)
    plan_tournament(world.tournament, now)
    delivery = OutboundEmail.objects.get(tournament=world.tournament, to_email=world.email)
    assert delivery.types == ["reminder", "change"]
    if legacy_payload:
        for key in ("parts", "scopes", "item_fp"):
            delivery.payload.pop(key, None)
        delivery.save(update_fields=["payload"])
    if disabled_by == "recipient":
        choices = {
            key: "on"
            for kind, key in (("reminder", "reminders"), ("change", "changes"))
            if kind in remaining
        }
        response = client.post(
            reverse("core:notify_manage", args=[world.optin.manage_token]), choices
        )
        assert response.status_code == 200
    else:
        world.conf.reminders_enabled = "reminder" in remaining
        world.conf.changes_enabled = "change" in remaining
        world.conf.save(update_fields=["reminders_enabled", "changes_enabled"])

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
    assert len(delivery.payload["lines"]) == len(remaining)
    assert ("14:00" in mail.outbox[0].body) is ("change" in remaining)
    assert "15:00" in mail.outbox[0].body
