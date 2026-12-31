"""One test message to given phones: the button in Site settings and ``manage.py send_test_push``.

It goes out in test mode too, and while sending is switched off, and it changes nothing here: a
phone the service refuses is only named.
"""

from __future__ import annotations

import time

from django.utils import timezone

from core.notifications.push import fcm, message
from core.notifications.push.drain import MANUAL_SECONDS


def send_test(devices) -> list[tuple[str, bool]]:
    """``(what the push service said, whether it took the message)`` for each device.
    ``fcm.NotConfigured`` without a usable key.

    The button waits for this in a web request, so it starts no message after ``MANUAL_SECONDS``,
    as a Run now does: ten phones on a service that does not answer would outlast the worker."""
    sender = fcm.configured_sender()
    stop = time.monotonic() + MANUAL_SECONDS
    results = []
    for device in devices:
        name = f"{device}, app {device.app_version or 'unknown'}"
        if time.monotonic() > stop:
            results.append((f"{name}: not tried, the push service took too long", False))
            continue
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
        results.append((f"{name}: {state}", taken))
    return results
