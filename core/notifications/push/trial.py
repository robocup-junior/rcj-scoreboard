"""One test message to given phones: the button in Site settings and ``manage.py send_test_push``.

It goes out in test mode too, and while sending is switched off, and it changes nothing here: a
phone the service refuses is only named.
"""

from __future__ import annotations

from django.utils import timezone

from core.notifications.push import fcm, message


def send_test(devices) -> list[tuple[str, bool]]:
    """``(what the push service said, whether it took the message)`` for each device.
    ``fcm.NotConfigured`` without a usable key."""
    sender = fcm.configured_sender()
    results = []
    for device in devices:
        outcome = sender.send(
            device.push_token,
            message.build(
                device,
                title="Test notification",
                body="Notifications from the scoreboard reach this device.",
                kind="test",
                path="/app/",
                now=timezone.now(),
            ),
        )
        taken = outcome.kind == fcm.SENT
        state = "accepted" if taken else f"not accepted ({outcome.code})"
        results.append((f"{device}, app {device.app_version or 'unknown'}: {state}", taken))
    return results
