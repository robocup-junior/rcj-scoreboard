"""The pre-create list of the setup wizard's "Breaks and ceremonies" step (S4, S12).

Ticking a line makes ordinary calendar events (``TeamEvent``), which the host then edits or
moves on the calendar. Lines: lunch every day, the opening, the award and the closing ceremony, and a
referee briefing for each discipline that has a league. Each line has an editable start time;
the opening ceremony defaults to one hour after the day starts. Adding never deletes and never
duplicates: a line whose event (same name and day, or made by this step for that day and since
renamed or moved) is already there is shown as present.
"""

from __future__ import annotations

import contextlib
import datetime
import zoneinfo
from dataclasses import dataclass

from django.db import transaction

from core.models import League, TeamEvent

#: The ``external_ref`` key that marks an event this step made: ``{"line": key, "day": ISO}``.
TAG = "setup_line"

#: The day when the tournament gives no hours.
FALLBACK_START = datetime.time(9, 0)
FALLBACK_END = datetime.time(17, 0)

#: The award ceremony's default start, on the last day (SRC-WIZ-2).
AWARD_START = datetime.time(15, 0)

DISCIPLINE_OF = {
    League.Type.RESCUE: TeamEvent.Discipline.RESCUE,
    League.Type.ONSTAGE: TeamEvent.Discipline.ONSTAGE,
    League.Type.SOCCER: TeamEvent.Discipline.SOCCER,
}


@dataclass(frozen=True)
class Line:
    key: str  # the form value, unique
    label: str
    name: str  # the event's name
    kind: str
    day: str  # "each", "first" or "last"
    start: datetime.time  # the default start
    minutes: int
    discipline: str = ""
    #: Days this line has no event on yet, as dates.
    missing: tuple[datetime.date, ...] = ()
    present: tuple[datetime.date, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def days_label(self) -> str:
        return {"each": "every day", "first": "the first day", "last": "the last day"}[self.day]


def event_days(tournament) -> list[datetime.date]:
    count = (tournament.end_date - tournament.start_date).days + 1
    return [tournament.start_date + datetime.timedelta(days=n) for n in range(max(count, 0))]


def _shift(time: datetime.time, minutes: int) -> datetime.time:
    base = datetime.datetime.combine(datetime.date.min, time) + datetime.timedelta(minutes=minutes)
    if base.date() != datetime.date.min:
        return time
    return base.time()


def _days_of(tournament, rule: str) -> list[datetime.date]:
    days = event_days(tournament)
    if not days:
        return []
    return {"each": days, "first": days[:1], "last": days[-1:]}[rule]


def _local_date(tournament, moment) -> datetime.date:
    return moment.astimezone(zoneinfo.ZoneInfo(tournament.timezone)).date()


def lines(tournament) -> list[Line]:
    """The lines on offer, each with the days that already have its event."""
    start = tournament.day_starts_at or FALLBACK_START
    end = tournament.day_ends_at or FALLBACK_END
    specs = [
        ("lunch", "Lunch", "Lunch", TeamEvent.Kind.LUNCH, "each", datetime.time(12, 0), 60, ""),
        (
            "opening",
            "Opening ceremony",
            "Opening ceremony",
            TeamEvent.Kind.CEREMONY,
            "first",
            _shift(start, 60),
            30,
            "",
        ),
        (
            "award",
            "Award ceremony",
            "Award ceremony",
            TeamEvent.Kind.AWARD,
            "last",
            AWARD_START,
            60,
            "",
        ),
        (
            "closing",
            "Closing ceremony",
            "Closing ceremony",
            TeamEvent.Kind.CEREMONY,
            "last",
            end,
            30,
            "",
        ),
    ]
    types = set(tournament.leagues.values_list("league_type", flat=True))
    for league_type in (League.Type.RESCUE, League.Type.ONSTAGE, League.Type.SOCCER):
        if league_type not in types:
            continue
        discipline = DISCIPLINE_OF[league_type]
        specs.append(
            (
                f"briefing-{discipline.value}",
                f"Referee briefing ({discipline.label})",
                f"Referee briefing, {discipline.label}",
                TeamEvent.Kind.BRIEFING,
                "first",
                _shift(start, -30),
                30,
                discipline.value,
            )
        )
    existing = list(tournament.team_events.all())
    out = []
    for key, label, name, kind, day, at, minutes, discipline in specs:
        days = _days_of(tournament, day)
        have = {
            _local_date(tournament, e.starts_at)
            for e in existing
            if e.name == name and e.kind == kind
        }
        # Events this step made carry a tag, so one the host renamed or moved still counts as
        # there on the day it was made for, and a re-run skips it (V5-17).
        for e in existing:
            tag = (e.external_ref or {}).get(TAG)
            if isinstance(tag, dict) and tag.get("line") == key:
                with contextlib.suppress(ValueError):
                    have.add(datetime.date.fromisoformat(tag.get("day", "")))
        out.append(
            Line(
                key,
                label,
                name,
                kind,
                day,
                at,
                minutes,
                discipline,
                missing=tuple(d for d in days if d not in have),
                present=tuple(d for d in days if d in have),
            )
        )
    return out


def parse_time(raw: str) -> datetime.time | None:
    try:
        return datetime.time.fromisoformat((raw or "").strip()).replace(second=0, microsecond=0)
    except ValueError:
        return None


def parse_minutes(raw) -> int | None:
    """A length in minutes (1 to 480) from a form value; ``None`` when it is not one."""
    raw = (raw or "").strip()
    if not raw.isdigit() or not 1 <= int(raw) <= 480:
        return None
    return int(raw)


def create(
    tournament, chosen: dict[str, str], minutes: dict[str, str] | None = None
) -> tuple[list[TeamEvent], list[str]]:
    """Make the ticked lines' missing events. ``chosen`` maps a line key to its start time
    ("HH:MM", empty for the default); ``minutes`` maps a line key to its length in minutes
    (empty or missing: the line's suggestion). Returns ``(created events, errors)``; any error means
    nothing is created. The caller holds the tournament lock inside a transaction."""
    by_key = {line.key: line for line in lines(tournament)}
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    plan, errors = [], []
    for key, raw in chosen.items():
        line = by_key.get(key)
        if line is None or not line.missing:
            continue
        at = parse_time(raw) if raw else line.start
        if at is None:
            errors.append(f"{line.label}: {raw!r} is not a time (use HH:MM).")
            continue
        raw_minutes = (minutes or {}).get(key, "")
        length_min = parse_minutes(raw_minutes) if raw_minutes else line.minutes
        if length_min is None:
            errors.append(f"{line.label}: {raw_minutes!r} is not a length in minutes (1 to 480).")
            continue
        length = datetime.timedelta(minutes=length_min)
        for day in line.missing:
            starts = datetime.datetime.combine(day, at, tzinfo=tz)
            ends = starts + length
            if ends.date() != day:
                errors.append(f"{line.label}: it would run past midnight.")
                break
            plan.append((line, starts, ends))
    if errors:
        return [], errors
    created = []
    with transaction.atomic():
        for line, starts, ends in plan:
            event = TeamEvent.objects.create(
                tournament=tournament,
                name=line.name,
                kind=line.kind,
                starts_at=starts,
                ends_at=ends,
                disciplines=line.discipline,
                external_ref={TAG: {"line": line.key, "day": starts.date().isoformat()}},
            )  # a draft (P-C19): published, with the rest, from the calendar; Public from its category
            created.append(event)
        for line, starts, _ends in plan:
            if line.key == "award" and starts.date() == tournament.end_date:
                cut_hours(tournament, starts.date(), starts.timetz().replace(tzinfo=None))
    return created, []


def cut_hours(tournament, day, at: datetime.time) -> int:
    """The award ceremony's hours cut, written once (CAL-8 b): on ``day`` every table's hours end
    at ``at``. The day becomes decided on every table that changes and stores its effective hours
    clipped to ``at``, so later moves of the ceremony never touch the hours. Returns the tables
    changed. One audit batch for the new rows; changed rows go through ``save``/``delete``."""
    from auditlog.models import LogEntry

    from core.audit import created_changes, log_bulk
    from core.availability import diff, intersect_windows
    from core.hours import TournamentHours
    from soccer.models import FieldAvailability, FieldHoursDay

    fields = list(tournament.fields.prefetch_related("leagues"))
    hours = TournamentHours(tournament, fields)
    new_rows, changed = [], 0
    for field in fields:
        current = hours.windows(field, day)
        clipped = intersect_windows(current, [(datetime.time.min, at)])
        if clipped == current:
            continue
        changed += 1
        if hours.decided(field, day):
            rows = list(FieldAvailability.objects.filter(field=field, date=day))
            change = diff(rows, clipped)
            for row, (starts_at, ends_at) in change.update:
                row.starts_at, row.ends_at = starts_at, ends_at
                row.save()
            new_rows += [
                FieldAvailability(field=field, date=day, starts_at=a, ends_at=b)
                for a, b in change.create
            ]
            for row in change.delete:
                row.delete()
        else:
            FieldHoursDay.objects.get_or_create(field=field, date=day)
            new_rows += [
                FieldAvailability(field=field, date=day, starts_at=a, ends_at=b) for a, b in clipped
            ]
    created = FieldAvailability.objects.bulk_create(new_rows)
    log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)
    return changed
