"""The text of a push message: a title, a few short lines and the page a tap opens (#746).

Google and Apple carry the text, so it holds only what, when and where. The service takes at
most 4096 bytes for one message; every part has its own limit far below that.
"""

from __future__ import annotations

import datetime as dt

from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext, ngettext

from core.notifications.wording import speaking

#: The Android notification channel the app creates.
ANDROID_CHANNEL = "scoreboard"
TITLE_BYTES = 200
BODY_BYTES = 600
PATH_BYTES = 1000
MAX_LINES = 3
#: How long an undelivered message without its own end is worth showing.
DEFAULT_TTL = dt.timedelta(days=1)


def cut(text: str, limit: int) -> str:
    """``text`` in at most ``limit`` UTF-8 bytes, ended at a word with "…" when shortened."""
    raw = text.encode()
    if len(raw) <= limit:
        return text
    short = raw[: limit - len("…".encode())].decode(errors="ignore")
    head, space, _rest = short.rpartition(" ")
    return (head if space else short).rstrip(" ,;:") + "…"


def _change_line(part: dict) -> str:
    change = part.get("change")
    if not change:
        return part["line"].split("\n")[0]
    # The labels of the rows that say where, as ``wording.describe_change`` writes them.
    where = (gettext("Field"), gettext("Location"))
    place = next((r["new"] for r in change["rows"] if r["label"] in where), "")
    return f"{change['item']}, {place}" if place else change["item"]


def build(*, title: str, body: str, kind: str, path: str, now, expires_at=None) -> dict:
    """The FCM v1 message without its ``token``."""
    if not path.startswith("/") or path.startswith("//") or len(path.encode()) > PATH_BYTES:
        path = "/"
    until = expires_at or now + DEFAULT_TTL
    seconds = max(1, int((until - now).total_seconds()))
    return {
        "notification": {"title": cut(title, TITLE_BYTES), "body": cut(body, BODY_BYTES)},
        "data": {"type": kind, "path": path},
        "android": {
            "priority": "HIGH",
            "ttl": f"{seconds}s",
            "notification": {"channel_id": ANDROID_CHANNEL},
        },
        "apns": {
            "headers": {
                "apns-priority": "10",
                "apns-push-type": "alert",
                "apns-expiration": str(int(until.timestamp())),
            },
            "payload": {"aps": {"sound": "default", "content-available": 1}},
        },
    }


def for_delivery(row, now) -> dict:
    """The message of a queued ``PushDelivery``, in the language the notice was written in."""
    with speaking(row.payload):
        return _for_delivery(row, now)


def _for_delivery(row, now) -> dict:
    from core.models import OutboundEmail

    payload = row.payload
    parts = payload.get("parts") or []
    if row.kind == OutboundEmail.Kind.REMINDER:
        title = payload.get("heading") or row.subject
        lines = [part["line"] for part in parts[:1]]
    else:
        title = row.subject
        lines = [_change_line(part) for part in parts[:MAX_LINES]]
        if len(parts) > MAX_LINES:
            more = len(parts) - MAX_LINES
            lines.append(ngettext("and %(n)s more", "and %(n)s more", more) % {"n": more})
    # Each line is cut on its own, so one long name cannot push out "and 2 more".
    body = "\n".join(cut(line, BODY_BYTES // (MAX_LINES + 1)) for line in lines)
    return build(
        title=title,
        body=body,
        kind=str(row.kind),
        path=payload.get("link_path") or "/",
        now=now,
        expires_at=parse_datetime(payload.get("expires_at") or ""),
    )
