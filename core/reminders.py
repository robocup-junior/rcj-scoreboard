"""Several reminders per kind of schedule item (S16, S26): the rules, with no database writes.

``NotificationSettings.reminder_plan`` holds, per kind, the minutes before the start that a
reminder goes out::

    {"offsets": {"briefing": [1440, 360, 15], "shift": [12], "match": [15, 10, 5]},
     "minimum": {"match": [5]},          # the least a team may be sent
     "once": {"<event pk>": ["2027-11-08T18:00:00+01:00"]}}   # fixed times of one-off events

* ``offsets`` are the tournament's reminders for a *recurring* kind, always relative to the
  start. A kind that is missing there uses the one old lead time (``reminder_lead_minutes``).
* ``once`` reminds about a single event at fixed times, for events that happen once.
* ``minimum`` is a floor: a team may set its own match reminders (``Team.reminder_minutes``),
  but its list always includes every minimum reminder. The planner adds them on top of whatever
  the team saved, so a minimum set after the team chose still holds.

Kinds: ``briefing`` (a referee briefing event), ``shift`` (a referee's match), ``match`` (a
team's match or Rescue run). Anything else is "other" and keeps the old single lead time.
"""

from __future__ import annotations

import datetime

from django.utils.dateparse import parse_datetime

BRIEFING, SHIFT, MATCH = "briefing", "shift", "match"
KINDS = (BRIEFING, SHIFT, MATCH)
LABELS = {
    BRIEFING: ("Referee briefing", "before the briefing"),
    SHIFT: ("Referee shift", "before a shift starts"),
    MATCH: ("Team match", "before each match (a team can set its own)"),
}
DEFAULTS = {BRIEFING: (1440, 360, 15), SHIFT: (12,), MATCH: (15, 10, 5)}
#: A reminder reaches at most this far back from the start (14 days).
MAX_MINUTES = 14 * 24 * 60
MAX_PER_KIND = 8
UNITS = (("minutes", 1), ("hours", 60), ("days", 1440))


def plan_of(conf) -> dict:
    plan = getattr(conf, "reminder_plan", None)
    return plan if isinstance(plan, dict) else {}


def _minutes(values) -> list[int]:
    """A clean, descending list of distinct minute counts."""
    out = set()
    for value in values or ():
        if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_MINUTES:
            out.add(value)
    return sorted(out, reverse=True)


def host_offsets(conf, kind: str) -> list[int] | None:
    """The tournament's reminders for ``kind``; ``None`` when it never set any."""
    stored = plan_of(conf).get("offsets", {})
    if not isinstance(stored, dict) or kind not in stored:
        return None
    return _minutes(stored[kind])


def minimum(conf, kind: str) -> list[int]:
    stored = plan_of(conf).get("minimum", {})
    return _minutes(stored.get(kind)) if isinstance(stored, dict) else []


def effective(conf, kind: str, own: list[int] | None = None) -> list[int] | None:
    """The reminders to send for ``kind``: the team's own list (``match`` only) or the
    tournament's, plus the minimum. ``None``: nothing configured, use the old lead time."""
    base = _minutes(own) if own is not None and kind == MATCH else host_offsets(conf, kind)
    floor = minimum(conf, kind)
    if base is None and not floor:
        return None
    return sorted(set(base or []) | set(floor), reverse=True)


def once_times(conf, event_pk: int) -> list[datetime.datetime]:
    stored = plan_of(conf).get("once", {})
    raw = stored.get(str(event_pk), []) if isinstance(stored, dict) else []
    found = []
    for value in raw:
        parsed = parse_datetime(value) if isinstance(value, str) else None
        if parsed is not None and parsed.tzinfo is not None:
            found.append(parsed)
    return sorted(found)


# -- reading and writing the form's rows ----------------------------------------------------


def split(minutes: int) -> tuple[int, str]:
    """``90`` is ``(90, "minutes")``, ``360`` is ``(6, "hours")``, ``1440`` is ``(1, "days")``."""
    for unit, size in reversed(UNITS):
        if minutes % size == 0:
            return minutes // size, unit
    return minutes, "minutes"


def describe(minutes: int) -> str:
    value, unit = split(minutes)
    return f"{value} {unit[:-1] if value == 1 else unit}"


def rows(minutes: list[int]) -> list[dict]:
    return [dict(zip(("value", "unit"), split(m), strict=True)) for m in minutes]


class ReminderError(ValueError):
    pass


def parse_rows(post, name: str) -> list[int]:
    """The minutes of one editor: ``<name>__value`` and ``<name>__unit`` lists, in step.

    A blank row is ignored; a bad one raises ``ReminderError`` naming it.
    """
    values, units = post.getlist(f"{name}__value"), post.getlist(f"{name}__unit")
    sizes = dict(UNITS)
    out = []
    for raw, unit in zip(values, units, strict=False):
        raw = raw.strip()
        if not raw:
            continue
        if unit not in sizes or not raw.isdigit() or int(raw) < 1:
            raise ReminderError(f"{raw!r} {unit} is not a time before the start.")
        minutes = int(raw) * sizes[unit]
        if minutes > MAX_MINUTES:
            raise ReminderError("A reminder can reach at most 14 days back.")
        out.append(minutes)
    out = _minutes(out)
    if len(out) > MAX_PER_KIND:
        raise ReminderError(f"At most {MAX_PER_KIND} reminders per kind.")
    return out


def parse_once(post, name: str, tz) -> list[str]:
    """Fixed reminder times (``datetime-local`` inputs, tournament time) as ISO strings."""
    out = []
    for raw in post.getlist(name):
        raw = raw.strip()
        if not raw:
            continue
        try:
            moment = datetime.datetime.fromisoformat(raw)
        except ValueError:
            raise ReminderError(f"{raw!r} is not a date and time.") from None
        out.append(moment.replace(tzinfo=tz).isoformat())
    return sorted(set(out))


def check_team_list(conf, own: list[int]) -> list[int]:
    """A team's own match reminders must keep the tournament's minimum: raise otherwise."""
    missing = [m for m in minimum(conf, MATCH) if m not in own]
    if missing:
        raise ReminderError(
            "The tournament requires at least these reminders: "
            + ", ".join(describe(m) + " before" for m in minimum(conf, MATCH))
            + "."
        )
    return own
