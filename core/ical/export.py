"""Build an iCal feed from export items (#411). No database access here besides the providers.

Providers (``core.ical.providers``) turn the schedule into ``ExportItem`` rows; this module only
serialises them with the ``icalendar`` library, so escaping, line folding and UTF-8 are never
hand-written. Times are written in UTC (``...Z``): no hand-built VTIMEZONE blocks, no DST mistakes;
the calendar app renders them locally.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import icalendar
from django.conf import settings

PRODID = "-//RCJ Scoreboard//iCal export//EN"
REFRESH = dt.timedelta(hours=1)


@dataclass(frozen=True)
class ExportItem:
    """One calendar entry. ``key`` is stable and unique ("match-12"); the UID is built from it."""

    key: str
    summary: str
    starts_at: dt.datetime  # aware
    ends_at: dt.datetime  # aware
    location: str = ""
    categories: tuple[str, ...] = ()
    url: str = ""
    #: Played or judged. A feed keeps it; the app's calendar leaves it out.
    finished: bool = False


@dataclass(frozen=True)
class ExportRequest:
    """What a feed is about. Providers read only what they need, and must honour ``public``:
    a team or referee feed is shared more widely than a staff one."""

    tournament: object
    scope: str
    leagues: list = field(default_factory=list)
    team: object | None = None
    referee: object | None = None
    #: Scope "user": an account that runs items but is no referee (the app's calendar, #746).
    user: object | None = None
    now: dt.datetime | None = None


def uid_host(fallback: str = "rcj-scoreboard") -> str:
    base = getattr(settings, "PUBLIC_BASE_URL", "") or ""
    return urlsplit(base).hostname or fallback


def build_calendar(
    items: Iterable[ExportItem], *, name: str, timezone: str, host: str, now: dt.datetime
) -> bytes:
    """The ``.ics`` body. Items past ``ICAL_EXPORT_MAX_EVENTS`` (latest first to go) are dropped."""
    rows = sorted(items, key=lambda i: (i.starts_at, i.key))[: settings.ICAL_EXPORT_MAX_EVENTS]
    cal = icalendar.Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "PUBLISH")
    cal.add("x-wr-calname", name)
    cal.add("x-wr-timezone", timezone)
    cal.add("refresh-interval", REFRESH, parameters={"VALUE": "DURATION"})
    cal.add("x-published-ttl", "PT1H")
    stamp = now.astimezone(dt.UTC)
    seen: set[str] = set()
    for item in rows:
        if item.key in seen:
            continue
        seen.add(item.key)
        event = icalendar.Event()
        event.add("uid", f"{item.key}@{host}")
        event.add("dtstamp", stamp)
        event.add("dtstart", item.starts_at.astimezone(dt.UTC))
        event.add("dtend", item.ends_at.astimezone(dt.UTC))
        event.add("summary", item.summary)
        if item.location:
            event.add("location", item.location)
        if item.categories:
            event.add("categories", list(item.categories))
        if item.url:
            event.add("url", item.url)
        cal.add_component(event)
    return cal.to_ical()


def etag_for(body: bytes) -> str:
    """A strong validator over the body, ignoring DTSTAMP (it changes on every build)."""
    stable = b"\n".join(line for line in body.split(b"\r\n") if not line.startswith(b"DTSTAMP"))
    return '"' + hashlib.sha256(stable).hexdigest()[:32] + '"'
