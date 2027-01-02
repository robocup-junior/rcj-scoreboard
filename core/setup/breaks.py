"""The pre-create list of the setup wizard's "Breaks and ceremonies" step (S4, S12).

Ticking a line makes ordinary calendar events (``TeamEvent``), which the host then edits or
moves on the calendar. Lines: lunch every day, the opening ceremony, one Award / closing ceremony, and a
referee briefing for each discipline that has a league. Each line has an editable start time;
the opening ceremony defaults to one hour after the day starts. Adding never deletes and never
duplicates: a line whose event (same name and day, or made by this step for that day and since
renamed or moved) is already there is shown as present.
"""

from __future__ import annotations

import contextlib
import datetime
import zoneinfo
from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction
from django.utils.translation import gettext as _

from core import audience
from core.calendar.hours import DEFAULT_DAY_START
from core.models import Field, League, TeamEvent
from core.team_events.categories import default_scheduling
from core.team_events.models import AVOID
from core.team_events.service import TeamEventError, TeamEventNeedsConfirmation
from core.team_events.writes import save_team_events

#: The ``external_ref`` key that marks an event this step made: ``{"line": key, "day": ISO}``,
#: plus ``CUT`` when the event cut that day's hours.
TAG = "setup_line"
#: ``{"at": "HH:MM", "after": bool}``: the hours of the tag's day start (``after``) or end at
#: ``at`` because of this event (``cut_hours``), so a notice can name it (SSC-039).
CUT = "hours_cut"

#: The day when the tournament gives no hours.
FALLBACK_START = DEFAULT_DAY_START

#: The one closing line (DW7-L40): the Award / closing ceremony. Anyone who wants more adds
#: calendar items with the ordinary form. Its default start, on the last day (SRC-WIZ-2).
AWARD_START = datetime.time(15, 0)
AWARD_NAME = "Award / closing ceremony"  # not translated: a stored name
#: Names an earlier version of this step gave the same line; an event with one still counts as there.
LEGACY_NAMES = {"award": ("Award ceremony",)}  # not translated: a stored name

DISCIPLINE_OF = {
    League.Type.RESCUE: TeamEvent.Discipline.RESCUE,
    League.Type.ONSTAGE: TeamEvent.Discipline.ONSTAGE,
    League.Type.SOCCER: TeamEvent.Discipline.SOCCER,
}


@dataclass(frozen=True)
class Line:
    key: str  # the form value, unique
    label: str
    name: str  # the event's name as it is stored: English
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
        return {
            "each": _("every day"),
            "first": _("the first day"),
            "last": _("the last day"),
        }[self.day]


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
    specs = [
        (
            "lunch",
            _("Lunch"),
            "Lunch",  # not translated: the stored name
            TeamEvent.Kind.LUNCH,
            "each",
            datetime.time(12, 0),
            60,
            "",
        ),
        (
            "opening",
            _("Opening ceremony"),
            "Opening ceremony",  # not translated: the stored name
            TeamEvent.Kind.CEREMONY,
            "first",
            _shift(start, 60),
            30,
            "",
        ),
        (
            "award",
            _("Award / closing ceremony"),
            AWARD_NAME,
            TeamEvent.Kind.AWARD,
            "last",
            AWARD_START,
            60,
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
                _("Referee briefing (%(sport)s)") % {"sport": discipline.label},
                f"Referee briefing, {discipline.label}",  # not translated: the stored name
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
            if e.name in (name, *LEGACY_NAMES.get(key, ())) and e.kind == kind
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
    tournament,
    chosen: dict[str, str],
    minutes: dict[str, str] | None = None,
    *,
    confirm: bool = False,
) -> tuple[list[TeamEvent], list[str]]:
    """Make the ticked lines' missing events. ``chosen`` maps a line key to its start time
    ("HH:MM", empty for the default); ``minutes`` maps a line key to its length in minutes
    (empty or missing: the line's suggestion). Returns ``(created events, errors)``; any error means
    nothing is created. The events go through ``save_team_events`` (one lock, one overlap check for
    the whole batch): warnings raise ``TeamEventNeedsConfirmation`` with nothing written, unless
    ``confirm`` ("Add them anyway")."""
    by_key = {line.key: line for line in lines(tournament)}
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    plan, errors = [], []
    for key, raw in chosen.items():
        line = by_key.get(key)
        if line is None or not line.missing:
            continue
        at = parse_time(raw) if raw else line.start
        if at is None:
            errors.append(
                _("%(item)s: %(typed)s is not a time (use HH:MM).")
                % {"item": line.label, "typed": repr(raw)}
            )
            continue
        raw_minutes = (minutes or {}).get(key, "")
        length_min = parse_minutes(raw_minutes) if raw_minutes else line.minutes
        if length_min is None:
            errors.append(
                _("%(item)s: %(typed)s is not a length in minutes (1 to 480).")
                % {"item": line.label, "typed": repr(raw_minutes)}
            )
            continue
        length = datetime.timedelta(minutes=length_min)
        for day in line.missing:
            starts = datetime.datetime.combine(day, at, tzinfo=tz)
            ends = starts + length
            if ends.date() != day:
                errors.append(_("%(item)s: it would run past midnight.") % {"item": line.label})
                break
            plan.append((line, starts, ends))
    if errors:
        return [], errors
    created: list[TeamEvent] = []
    warnings: list = []
    by_line: dict[str, list] = {}
    for line, starts, ends in plan:
        by_line.setdefault(line.key, []).append((line, {"start": starts, "end": ends}))
    try:
        with transaction.atomic():
            for rows in by_line.values():
                line = rows[0][0]
                form = _form_data(tournament, line)
                items = [item for _line, item in rows]
                try:
                    made = save_team_events(tournament, form, items, confirm=confirm)
                except TeamEventNeedsConfirmation as exc:
                    warnings += [w for w in exc.warnings if w not in warnings]
                    continue
                for event in made:
                    # The tag marks an event this step made, so a re-run skips it (V5-17).
                    day = _local_date(tournament, event.starts_at)
                    event.external_ref = {TAG: {"line": line.key, "day": day.isoformat()}}
                    event.save(update_fields=["external_ref", "updated_at"])
                created += made
            if warnings:
                # Nothing is written until the host confirms: one list for every line.
                raise TeamEventNeedsConfirmation(warnings)
            for line, starts, ends in plan:
                # TP-13 b: no match before the opening ceremony ends or after the award /
                # closing ceremony starts (the first and the last day).
                if line.key == "opening" and starts.date() == tournament.start_date:
                    at, after = ends.timetz().replace(tzinfo=None), True
                elif line.key == "award" and starts.date() == tournament.end_date:
                    at, after = starts.timetz().replace(tzinfo=None), False
                else:
                    continue
                if cut_hours(tournament, starts.date(), at, after=after):
                    _record_cut(created, line.key, starts.date(), at, after=after)
    except TeamEventError as exc:
        return [], [f"{error}" for error in exc.errors]
    return created, []


def _form_data(tournament, line: Line) -> dict:
    """The part of a line's events they share, in the shape ``save_team_events`` wants."""
    scheduling = default_scheduling(tournament, line.kind)
    return {
        "name": line.name,
        "kind": line.kind,
        "staff": "",
        "audience": audience.from_scope(disciplines=(line.discipline,) if line.discipline else ()),
        "scheduling": scheduling,
        "grid_after": "restart" if scheduling == AVOID else "",
    }


def cut_hours(tournament, day, at: datetime.time, *, after: bool = False) -> int:
    """A ceremony's hours cut, written once (CAL-8 b, TP-13 b): on ``day`` every table's hours end
    at ``at`` (the award / closing ceremony, on the last day), or with ``after=True`` start at
    ``at`` (the opening ceremony, on the first day). The day becomes decided on every table that changes and stores its effective hours
    clipped to ``at``, so later moves of the ceremony never touch the hours. Returns the tables
    changed. One audit batch for the new rows; changed rows go through ``save``/``delete``."""
    from auditlog.models import LogEntry

    from core.activity.audit import created_changes, log_bulk
    from core.calendar.availability import diff, intersect_windows
    from core.calendar.hours import TournamentHours
    from soccer.models import FieldAvailability, FieldHoursDay

    # Rooms are left alone: calendar items never check hours.
    fields = list(tournament.fields.exclude(group=Field.Group.ROOM).prefetch_related("leagues"))
    hours = TournamentHours(tournament, fields)
    new_rows, changed = [], 0
    for field in fields:
        current = hours.windows(field, day)
        keep = [(at, datetime.time.max)] if after else [(datetime.time.min, at)]
        clipped = intersect_windows(current, keep)
        if clipped == current:
            continue
        changed += 1
        # Marked first: a day decided by its rows alone stays decided when the cut empties it.
        FieldHoursDay.objects.get_or_create(field=field, date=day)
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
            new_rows += [
                FieldAvailability(field=field, date=day, starts_at=a, ends_at=b) for a, b in clipped
            ]
    created = FieldAvailability.objects.bulk_create(new_rows)
    log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)
    return changed


def _record_cut(events, key: str, day: datetime.date, at: datetime.time, *, after: bool) -> None:
    """Note on the event of line ``key`` on ``day`` that it cut that day's hours at ``at``."""
    for event in events:
        tag = event.external_ref[TAG]
        if tag["line"] == key and tag["day"] == day.isoformat():
            tag[CUT] = {"at": f"{at:%H:%M}", "after": after}
            event.save(update_fields=["external_ref", "updated_at"])


@dataclass(frozen=True)
class HoursCut:
    """A calendar item that cut a day's hours: they start at ``at`` (``after``) or end there."""

    name: str
    at: datetime.time
    after: bool

    @property
    def reason(self) -> str:
        text = (
            _("It opens late because the %(item)s runs until %(time)s.")
            if self.after
            else _("It closes early because the %(item)s starts at %(time)s.")
        )
        return text % {"item": self.name, "time": f"{self.at:%H:%M}"}


def hours_cuts(tournament) -> dict[datetime.date, list[HoursCut]]:
    """``{day: [HoursCut]}``: the calendar items that cut the tables' hours, under their current
    name. An item deleted since gives no reason, and so does one moved since: it no longer ends
    (opening) or starts (award) at the cut on that day, so its time would be wrong."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    out = defaultdict(list)
    events = TeamEvent.objects.filter(
        tournament=tournament, **{f"external_ref__{TAG}__has_key": CUT}
    ).only("name", "external_ref", "starts_at", "ends_at")
    for event in events:
        tag = event.external_ref[TAG]
        cut = tag[CUT]
        day = datetime.date.fromisoformat(tag["day"])
        at = datetime.time.fromisoformat(cut["at"])
        edge = (event.ends_at if cut["after"] else event.starts_at).astimezone(tz)
        if edge.date() != day or edge.time().replace(second=0, microsecond=0) != at:
            continue
        out[day].append(HoursCut(event.name, at, cut["after"]))
    return dict(out)
