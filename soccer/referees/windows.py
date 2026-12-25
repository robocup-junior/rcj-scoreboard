"""When a referee can be there, as an import file writes it: ``;``-separated windows on the
tournament's clock."""

import datetime
import re
import zoneinfo

from django.core.exceptions import ValidationError

from core.people.availability import check_window_in_tournament, window_cell

Window = tuple[datetime.datetime, datetime.datetime]

_WINDOW_FORMAT = (
    'Expected "YYYY-MM-DD HH:MM-HH:MM" or "YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM", separated by ";"'
)
_DATE = r"(\d{4}-\d{2}-\d{2})"
_TIME = r"(\d{1,2}:\d{2})"
_SAME_DAY_WINDOW = re.compile(rf"{_DATE}\s+{_TIME}\s*-\s*{_TIME}")
_SPAN_WINDOW = re.compile(rf"{_DATE}\s+{_TIME}\s*-\s*{_DATE}\s+{_TIME}")


def windows_from_iso(pairs) -> list[Window]:
    """``ParsedRow.data["windows"]`` (``[start_iso, end_iso]`` pairs) as aware datetimes."""
    return [
        (datetime.datetime.fromisoformat(s), datetime.datetime.fromisoformat(e)) for s, e in pairs
    ]


def windows_to_iso(windows) -> list[list[str]]:
    """The JSON-safe inverse of ``windows_from_iso``."""
    return [[start.isoformat(), end.isoformat()] for start, end in windows]


class _NonexistentTime(ValueError):
    """A wall-clock time the zone skips (the spring-forward gap)."""


def _moment(date_text: str, time_text: str, tz: zoneinfo.ZoneInfo) -> datetime.datetime:
    hour, minute = time_text.split(":")
    wall = datetime.datetime.combine(
        datetime.date.fromisoformat(date_text), datetime.time(int(hour), int(minute))
    )
    aware = wall.replace(tzinfo=tz)
    # A skipped time does not survive the trip through UTC: it comes back an hour later.
    # An ambiguous one (clocks go back) does survive and reads as its first occurrence.
    if aware.astimezone(datetime.UTC).astimezone(tz).replace(tzinfo=None) != wall:
        raise _NonexistentTime(
            f'"{date_text} {wall:%H:%M}" doesn\'t exist in {tz.key} (clocks change)'
        )
    return aware


def parse_windows(text: str, tz: zoneinfo.ZoneInfo) -> list[Window]:
    """``;``-separated availability windows as aware ``(start, end)`` pairs; ``ValueError`` if bad."""
    windows = []
    for item in text.split(";"):
        item = item.strip()
        if not item:
            continue
        try:
            if m := _SAME_DAY_WINDOW.fullmatch(item):
                day, start_time, end_time = m.groups()
                start, end = _moment(day, start_time, tz), _moment(day, end_time, tz)
            elif m := _SPAN_WINDOW.fullmatch(item):
                start_day, start_time, end_day, end_time = m.groups()
                start, end = _moment(start_day, start_time, tz), _moment(end_day, end_time, tz)
            else:
                raise ValueError(item)
        except _NonexistentTime as exc:
            raise ValueError(f'Window "{item}": {exc}.') from None
        except ValueError:
            if hint := _midnight_hint(item):
                raise ValueError(
                    f'Window "{item}" uses 24:00. Write midnight as 00:00 of the next day: '
                    f'"{hint}".'
                ) from None
            raise ValueError(f'Cannot read window "{item}". {_WINDOW_FORMAT}.') from None
        # Aware datetimes sharing one tzinfo compare by wall clock; compare real instants.
        start_utc, end_utc = start.astimezone(datetime.UTC), end.astimezone(datetime.UTC)
        if end_utc < start_utc:
            raise ValueError(f'Window "{item}" ends before it starts.')
        if end_utc == start_utc:
            raise ValueError(f'Window "{item}" starts and ends at the same time.')
        windows.append((start, end))
    return windows


def tournament_windows(text: str, tournament, tz: zoneinfo.ZoneInfo) -> list[Window]:
    """``parse_windows`` without repeats; ``ValueError`` too for one outside the tournament."""
    windows = list(dict.fromkeys(parse_windows(text, tz)))
    for start, end in windows:
        try:
            check_window_in_tournament(tournament, start, end)
        except ValidationError as exc:
            raise ValueError(f"{window_cell(start, end, tz)}: {exc.messages[0]}") from None
    return windows


def _midnight_hint(item: str) -> str | None:
    """``item`` with each 24:00 written as 00:00 of the next day; None if it has no 24:00."""
    if m := _SAME_DAY_WINDOW.fullmatch(item):
        day, start_time, end_time = m.groups()
        start_day = end_day = day
    elif m := _SPAN_WINDOW.fullmatch(item):
        start_day, start_time, end_day, end_time = m.groups()
    else:
        return None
    if "24:00" not in (start_time, end_time):
        return None
    try:
        start_day = datetime.date.fromisoformat(start_day)
        end_day = datetime.date.fromisoformat(end_day)
    except ValueError:  # not a real date: the generic message fits better
        return None
    next_day = datetime.timedelta(days=1)
    if m.re is _SAME_DAY_WINDOW and start_time == "24:00":
        end_day += next_day  # "24:00-02:00" is the small hours of the next day
    if start_time == "24:00":
        start_day, start_time = start_day + next_day, "00:00"
    if end_time == "24:00":
        end_day, end_time = end_day + next_day, "00:00"
    return f"{start_day} {start_time} - {end_day} {end_time}"


def window_warning(name: str, windows, tz) -> str | None:
    """Windows that overlap or meet stay separate rows, and auto-place needs one window to
    hold a whole match; say so and suggest the one window they add up to."""
    spans = sorted(
        (start.astimezone(datetime.UTC), end.astimezone(datetime.UTC)) for start, end in windows
    )
    groups: list[list[tuple]] = []
    for span in spans:
        if groups and span[0] <= max(end for _, end in groups[-1]):
            groups[-1].append(span)
        else:
            groups.append([span])
    clashes = [group for group in groups if len(group) > 1]
    if not clashes:
        return None
    parts = []
    for group in clashes:
        overlap = any(
            later[0] < max(end for _, end in group[:i]) for i, later in enumerate(group) if i
        )
        shown = " and ".join(window_cell(start, end, tz) for start, end in group)
        merged = window_cell(group[0][0], max(end for _, end in group), tz)
        parts.append(
            f'{shown} {"overlap" if overlap else "meet"}; write "{merged}" '
            "if that is one stretch of time"
        )
    return (
        f"{name}: {'. '.join(parts)}. They are kept as separate windows, and automatic scheduling "
        "only assigns a match that fits inside one window."
    )
