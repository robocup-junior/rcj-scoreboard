"""The text of a push message: a title, a few short lines and the page a tap opens (#746).

Google and Apple carry the message, so it is encrypted for the phone (``webpush``). A phone that
gave no key gets only the news that there is something to read, never the text. The service takes
at most 4096 bytes for one message; every part has its own limit far below that.
"""

from __future__ import annotations

import datetime as dt
import json

from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext, ngettext

from core.notifications.push import webpush
from core.notifications.wording import speaking

#: The Android notification channel the app creates.
ANDROID_CHANNEL = "scoreboard"
TITLE_BYTES = 200
BODY_BYTES = 600
PATH_BYTES = 500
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


def build(device, *, title: str, body: str, kind: str, path: str, now, expires_at=None) -> dict:
    """The FCM v1 message for ``device``, without its ``token``.

    An Android phone with a key gets data only: its app decrypts and shows it. An iPhone always
    shows a notification, so it gets the neutral one, which the app's extension replaces."""
    if not path.startswith("/") or path.startswith("//") or len(path.encode()) > PATH_BYTES:
        path = "/"
    until = expires_at or now + DEFAULT_TTL
    seconds = max(1, int((until - now).total_seconds()))
    aps = {"sound": "default", "content-available": 1}
    message = {
        "data": {"path": "/app/"},
        "android": {"priority": "HIGH", "ttl": f"{seconds}s"},
        "apns": {
            "headers": {
                "apns-priority": "10",
                "apns-push-type": "alert",
                "apns-expiration": str(int(until.timestamp())),
            },
            "payload": {"aps": aps},
        },
    }
    if device.push_key:
        content = {
            "title": cut(title, TITLE_BYTES),
            "body": cut(body, BODY_BYTES),
            "type": kind,
            "path": path,
        }
        text = json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()
        message["data"]["encrypted"] = webpush.encrypt(text, device.push_key, device.push_secret)
        aps["mutable-content"] = 1
    if not device.push_key or device.platform == device.Platform.IOS:
        message["notification"] = {
            "title": gettext("News from the scoreboard"),
            "body": gettext("Open the app to read it."),
        }
        message["android"]["notification"] = {"channel_id": ANDROID_CHANNEL}
    return message


def for_row(row, device, now) -> dict:
    """The message of a queued row for one phone, in the language the notice was written in."""
    with speaking(row.payload):
        title, body = _text(row)
        return build(
            device,
            title=title,
            body=body,
            kind=str(row.kind),
            path=row.payload.get("link_path") or "/",
            now=now,
            expires_at=parse_datetime(row.payload.get("expires_at") or ""),
        )


def text(row) -> str:
    """The text of the message, for its page."""
    with speaking(row.payload):
        title, body = _text(row)
    return f"{cut(title, TITLE_BYTES)}\n{cut(body, BODY_BYTES)}"


def _text(row) -> tuple[str, str]:
    from core.models import OutboundEmail

    payload = row.payload
    parts = payload.get("parts") or [{"line": line} for line in payload.get("lines") or []]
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
    return title, "\n".join(cut(line, BODY_BYTES // (MAX_LINES + 1)) for line in lines)
