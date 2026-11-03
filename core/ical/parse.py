"""Parse an iCal feed into plain occurrences (#411). Pure: no database, no network.

Only SUMMARY, DTSTART, DTEND (or DURATION), LOCATION, CATEGORIES, UID, STATUS, RRULE/EXDATE/RDATE
and RECURRENCE-ID are read. Descriptions, attendees, organisers, attachments and links are dropped
on purpose (privacy). Recurrences are expanded only inside the tournament window.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events
from django.conf import settings

SUMMARY_MAX = 200
LOCATION_MAX = 200
CATEGORY_MAX = 100
CATEGORIES_MAX = 20
UID_MAX = 255

_CONTROL = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\\u2028\\u2029\\u202a-\\u202e\\u2066-\\u2069]"
)
_SPACE = re.compile(r"\s+")


class FeedParseError(Exception):
    """The file is not usable. The message is safe to show to hosts."""


@dataclass(frozen=True)
class ParsedEvent:
    uid: str
    recurrence_key: str  # "" for a single event, else the occurrence's ORIGINAL start (ISO)
    summary: str
    location: str
    categories: tuple[str, ...]
    starts_at: dt.datetime  # aware, tournament zone
    ends_at: dt.datetime  # aware, tournament zone; exclusive
    all_day: bool

    def source_hash_parts(self) -> tuple:
        return (self.summary, self.starts_at.isoformat(), self.ends_at.isoformat(), self.location)


@dataclass
class ParseResult:
    events: list[ParsedEvent] = field(default_factory=list)
    cancelled: int = 0  # occurrences dropped because STATUS:CANCELLED
    invalid: int = 0  # zero or negative length, or no usable start
    outside_window: int = 0  # series with no occurrence near the tournament dates
    unknown_timezone: int = 0  # events whose TZID could not be resolved (read as tournament zone)


def clean_text(value, limit: int) -> str:
    """Strip control and bidi-override characters, collapse whitespace, bound the length. The
    result is plain text: templates autoescape it, nothing here marks it safe."""
    text = _CONTROL.sub("", str(value or ""))
    text = _SPACE.sub(" ", text).strip()
    return text[:limit]


def _as_aware(value, tz: ZoneInfo) -> tuple[dt.datetime, bool]:
    """(aware datetime in ``tz``, all_day). Dates become local midnight; floating times are read
    as ``tz``."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=tz), False
        return value.astimezone(tz), False
    return dt.datetime.combine(value, dt.time.min, tzinfo=tz), True


def _key(value, tz: ZoneInfo) -> str:
    if isinstance(value, dt.datetime):
        aware, _ = _as_aware(value, tz)
        return aware.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    return value.isoformat()


def _categories(component) -> tuple[str, ...]:
    raw = component.get("CATEGORIES")
    items: list[str] = []
    for group in raw if isinstance(raw, list) else [raw]:
        if group is None:
            continue
        cats = getattr(group, "cats", None)
        items.extend(str(c) for c in (cats if cats is not None else [group]))
    cleaned = [clean_text(c, CATEGORY_MAX) for c in items]
    return tuple(c for c in cleaned if c)[:CATEGORIES_MAX]


def parse_feed(raw: bytes, *, tz: ZoneInfo, window: tuple[dt.date, dt.date]) -> ParseResult:
    """Parse ``raw`` and return the occurrences touching ``window`` (first day, last day), padded by
    one day for zone differences. Raises ``FeedParseError`` for a file that is not iCal or has more
    than ``ICAL_MAX_EVENTS`` occurrences."""
    if not raw or not raw.strip():
        raise FeedParseError("The calendar is empty.")
    if b"BEGIN:VCALENDAR" not in raw[:4096].upper() and b"BEGIN:VCALENDAR" not in raw.upper():
        raise FeedParseError("That address does not return an iCal calendar (.ics).")
    try:
        calendar = icalendar.Calendar.from_ical(raw)
    except Exception:
        raise FeedParseError("The calendar file could not be read; it is not valid iCal.") from None
    if not isinstance(calendar, icalendar.Calendar):
        raise FeedParseError("That address does not return an iCal calendar (.ics).")

    result = ParseResult()
    series_uids: set[str] = set()  # UIDs that are recurring or have overrides
    for comp in calendar.walk("VEVENT"):
        uid = str(comp.get("UID", ""))
        if comp.get("RRULE") is not None or comp.get("RDATE") is not None:
            series_uids.add(uid)
        if comp.get("RECURRENCE-ID") is not None:
            series_uids.add(uid)
        start_prop = comp.get("DTSTART")
        try:
            if (
                start_prop is not None
                and "TZID" in getattr(start_prop, "params", {})
                and isinstance(start_prop.dt, dt.datetime)
                and start_prop.dt.tzinfo is None
            ):
                result.unknown_timezone += 1
        except Exception:  # a broken date is counted as invalid below
            continue

    lo = dt.datetime.combine(window[0] - dt.timedelta(days=1), dt.time.min, tzinfo=tz)
    hi = dt.datetime.combine(window[1] + dt.timedelta(days=2), dt.time.min, tzinfo=tz)
    try:
        query = recurring_ical_events.of(
            calendar, keep_recurrence_attributes=True, skip_bad_series=True
        )
        components = query.between(lo, hi)
    except Exception:
        raise FeedParseError("The calendar's repeat rules could not be expanded.") from None
    if len(components) > settings.ICAL_MAX_EVENTS:
        raise FeedParseError(
            f"The calendar has more than {settings.ICAL_MAX_EVENTS} events in the tournament window."
        )

    seen: set[tuple[str, str]] = set()
    seen_uids: set[str] = set()  # UIDs with an occurrence in the window (cancelled ones too)
    for comp in components:
        uid = clean_text(comp.get("UID", ""), UID_MAX)
        if not uid:
            result.invalid += 1
            continue
        seen_uids.add(uid)
        if str(comp.get("STATUS", "")).upper() == "CANCELLED":
            result.cancelled += 1
            continue
        try:
            start_prop = comp.get("DTSTART")
            try:
                end_value = comp.end
            except Exception:
                end_value = None
            if start_prop is None:
                result.invalid += 1
                continue
            starts_at, all_day = _as_aware(start_prop.dt, tz)
            if end_value is None:
                end_value = start_prop.dt + (dt.timedelta(days=1) if all_day else dt.timedelta())
            ends_at, _ = _as_aware(end_value, tz)
            if ends_at <= starts_at:
                result.invalid += 1
                continue
            original = comp.get("RECURRENCE-ID")
            recurring = str(comp.get("UID", "")) in series_uids and original is not None
            key = _key(original.dt, tz) if recurring else ""
        except Exception:  # a broken date or zone in one event must not sink the feed
            result.invalid += 1
            continue
        if (uid, key) in seen:
            continue
        seen.add((uid, key))
        result.events.append(
            ParsedEvent(
                uid=uid,
                recurrence_key=key,
                summary=clean_text(comp.get("SUMMARY", ""), SUMMARY_MAX),
                location=clean_text(comp.get("LOCATION", ""), LOCATION_MAX),
                categories=_categories(comp),
                starts_at=starts_at,
                ends_at=ends_at,
                all_day=all_day,
            )
        )
    all_uids = {clean_text(c.get("UID", ""), UID_MAX) for c in calendar.walk("VEVENT")}
    result.outside_window = len(all_uids - seen_uids - {""})
    result.events.sort(key=lambda e: (e.starts_at, e.uid, e.recurrence_key))
    return result
