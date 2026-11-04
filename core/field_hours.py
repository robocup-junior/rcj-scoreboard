"""The bulk field-hours editor (W-11): days x fields, with "apply to all".

One window per field and day is what the grid edits. A day that already holds several windows
(a lunch gap painted in, say) shows them as text and is left alone here; the calendar's
painting edits those. Precedence when several boxes cover one cell: the cell itself, then its
field's "all days" pair, then the day's "all fields" pair (the widest wins, so "apply to all"
does what it says).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from core.availability import diff
from soccer.models import FieldAvailability

_FORMATS = ("%H:%M", "%H:%M:%S")


def days_of(tournament) -> list[datetime.date]:
    n = (tournament.end_date - tournament.start_date).days + 1
    return [tournament.start_date + datetime.timedelta(days=i) for i in range(n)]


def parse_time(raw: str) -> datetime.time | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in _FORMATS:
        try:
            return datetime.datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    raise ValueError(raw)


@dataclass
class Cell:
    field: object
    day: datetime.date
    windows: list = field(default_factory=list)  # existing FieldAvailability rows

    @property
    def editable(self) -> bool:
        return len(self.windows) <= 1

    @property
    def start(self):
        return self.windows[0].starts_at if len(self.windows) == 1 else None

    @property
    def end(self):
        return self.windows[0].ends_at if len(self.windows) == 1 else None

    @property
    def text(self) -> str:
        return ", ".join(f"{w.starts_at:%H:%M}-{w.ends_at:%H:%M}" for w in self.windows)


def grid(fields, days) -> list[tuple[object, list[Cell]]]:
    """``[(field, [Cell per day])]`` from the fields' availability (prefetch it)."""
    rows = []
    for f in fields:
        by_day: dict[datetime.date, list] = {}
        for w in sorted(f.availability.all(), key=lambda w: (w.date, w.starts_at)):
            by_day.setdefault(w.date, []).append(w)
        rows.append((f, [Cell(f, d, by_day.get(d, [])) for d in days]))
    return rows


@dataclass
class Plan:
    errors: list[str] = field(default_factory=list)
    #: (field, day, wanted (start, end) or None to close, the Cell)
    changes: list[tuple] = field(default_factory=list)


def _pair(post, start_key, end_key, label, errors):
    """``(start, end)`` from two boxes: both, neither (``None``), or an error."""
    try:
        start, end = parse_time(post.get(start_key, "")), parse_time(post.get(end_key, ""))
    except ValueError:
        errors.append(f"{label}: use times like 09:20.")
        return None
    if start is None and end is None:
        return None
    if start is None or end is None:
        errors.append(f"{label}: fill in both the opening and the closing time.")
        return None
    if end <= start:
        errors.append(f"{label}: the closing time must be after the opening time.")
        return None
    return start, end


def plan(post, rows, days) -> Plan:
    """What ``post`` asks for, over ``rows`` from ``grid``. Nothing is written here."""
    result = Plan()
    all_days = {
        d: _pair(post, f"all_start_{d}", f"all_end_{d}", f"All fields, {d:%a %d %b}", result.errors)
        for d in days
    }
    for f, cells in rows:
        whole_row = _pair(
            post, f"row_start_{f.pk}", f"row_end_{f.pk}", f"{f.name}, all days", result.errors
        )
        for cell in cells:
            if not cell.editable:
                continue
            label = f"{f.name}, {cell.day:%a %d %b}"
            key = (f.pk, cell.day)
            own = _pair(
                post, f"start_{key[0]}_{key[1]}", f"end_{key[0]}_{key[1]}", label, result.errors
            )
            had_boxes = f"start_{key[0]}_{key[1]}" in post
            wanted = all_days[cell.day] or whole_row or own
            if wanted is None:
                # Both boxes emptied on a day that had hours: the host closed the day.
                if (
                    own is None
                    and had_boxes
                    and cell.windows
                    and not (
                        post.get(f"start_{key[0]}_{key[1]}") or post.get(f"end_{key[0]}_{key[1]}")
                    )
                ):
                    result.changes.append((f, cell.day, None, cell))
                continue
            current = (cell.start, cell.end) if cell.windows else None
            if wanted != current:
                result.changes.append((f, cell.day, wanted, cell))
    return result


def apply(changes) -> dict:
    """Write ``changes`` row by row (so the audit log sees each). Returns counts."""
    counts = {"set": 0, "closed": 0}
    for f, day, wanted, cell in changes:
        if wanted is None:
            for row in cell.windows:
                row.delete()
            counts["closed"] += 1
            continue
        change = diff(cell.windows, [wanted])
        for row, (starts_at, ends_at) in change.update:
            row.starts_at, row.ends_at = starts_at, ends_at
            row.save()
        for starts_at, ends_at in change.create:
            FieldAvailability(field=f, date=day, starts_at=starts_at, ends_at=ends_at).save()
        counts["set"] += 1
    return counts


def stranded_matches(tournament, field_ids) -> int:
    """Scheduled matches on ``field_ids`` that no longer fit one of their field's windows."""
    import zoneinfo

    from soccer.models import Match
    from soccer.scheduling import effective_match_duration

    tz = zoneinfo.ZoneInfo(tournament.timezone)
    windows: dict[int, list] = {}
    for w in FieldAvailability.objects.filter(field_id__in=field_ids):
        windows.setdefault(w.field_id, []).append(
            (
                datetime.datetime.combine(w.date, w.starts_at, tzinfo=tz),
                datetime.datetime.combine(w.date, w.ends_at, tzinfo=tz),
            )
        )
    matches = Match.objects.filter(
        field_id__in=field_ids, scheduled_start__isnull=False, status=Match.Status.SCHEDULED
    ).select_related(
        "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
    )
    count = 0
    for match in matches:
        end = match.scheduled_start + effective_match_duration(match)
        if not any(
            ws <= match.scheduled_start and end <= we for ws, we in windows.get(match.field_id, [])
        ):
            count += 1
    return count
