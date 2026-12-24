"""When a person can help: windows on ``core.PersonAvailability``, one list for everybody.

A volunteer ticks the days they can come, and for each either the whole day or a from-to time.
Referee planning, the referee calendar and the planners read these rows; nothing copies them.
"""

import datetime
import zoneinfo

from django.core.exceptions import ValidationError

from core.calendar.availability import merge

_MIDNIGHT_CLIP = datetime.time(23, 59)


def format_window(start: datetime.datetime, end: datetime.datetime, tz) -> str:
    """``Sat 14 Mar 09:00-17:00 CET`` on ``tz``'s wall clock; the end names its day when that
    differs, and the start its zone when summer time starts or ends in between."""
    from core.calendar.hours import day_label

    start, end = start.astimezone(tz), end.astimezone(tz)
    first = f"{day_label(start.date())} {start:%H:%M}"
    if start.tzname() != end.tzname():
        first += f" {start:%Z}"
    if start.date() == end.date():
        return f"{first}-{end:%H:%M %Z}"
    return f"{first} - {day_label(end.date())} {end:%H:%M %Z}"


def window_cell(start: datetime.datetime, end: datetime.datetime, tz) -> str:
    """The window as an import file writes it (``core.referees.csv_import.parse_windows``)."""
    start, end = start.astimezone(tz), end.astimezone(tz)
    if start.date() == end.date():
        return f"{start:%Y-%m-%d %H:%M}-{end:%H:%M}"
    return f"{start:%Y-%m-%d %H:%M} - {end:%Y-%m-%d %H:%M}"


def _availability_bounds(tournament) -> tuple[datetime.datetime, datetime.datetime]:
    """The first midnight and the midnight after the last day volunteers can help
    (``availability_days``), on the tournament clock."""
    from core.calendar.hours import availability_days

    t = tournament
    days = availability_days(t)
    try:
        tz = zoneinfo.ZoneInfo(t.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValidationError(
            f"Tournament timezone {t.timezone!r} is not a valid "
            "IANA zone; cannot evaluate availability window."
        ) from exc
    start = datetime.datetime.combine(days[0], datetime.time(), tzinfo=tz)
    end = datetime.datetime.combine(
        days[-1] + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
    )
    return start, end


def check_window_in_tournament(tournament, starts_at, ends_at) -> None:
    """Raise ``ValidationError`` unless the window overlaps the days volunteers can help."""
    window_start, window_end = _availability_bounds(tournament)
    if ends_at <= window_start or starts_at >= window_end:
        first, last = window_start, window_end - datetime.timedelta(days=1)
        raise ValidationError(
            {
                "starts_at": "Availability window is fully outside the tournament's days "
                f"({first.day} {first:%b %Y} to {last.day} {last:%b %Y}, {tournament.timezone})."
            }
        )


def whole_day_hours(tournament) -> tuple[datetime.time, datetime.time] | None:
    """The hours a "whole day" covers: from the earliest start to the latest end of the
    tournament's daily window and its leagues' own, or ``None`` when none is set (then a whole
    day is the whole calendar day)."""
    leagues = list(tournament.leagues.all())
    for league in leagues:
        league.tournament = tournament  # a league without hours of its own reads the tournament's
    windows = [w for w in (tournament.time_window(), *(lg.time_window() for lg in leagues)) if w]
    if not windows:
        return None
    return min(w.starts_at for w in windows), max(w.ends_at for w in windows)


def day_window(tournament, day: datetime.date, picked, *, whole=None):
    """The aware ``(start, end)`` of ``day`` for a pick: ``(from, to)`` times, or ``None`` for the
    whole day (``whole``: :func:`whole_day_hours`, read once for several days)."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    if picked is None:
        picked = whole
    if picked is None:
        start = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
        return start, start + datetime.timedelta(days=1)
    return (
        datetime.datetime.combine(day, picked[0], tzinfo=tz),
        datetime.datetime.combine(day, picked[1], tzinfo=tz),
    )


def time_exists(day: datetime.date, time: datetime.time, tz) -> bool:
    """Whether ``time`` is on ``tz``'s clock on ``day``: not in the hour the clocks skip."""
    local = datetime.datetime.combine(day, time, tzinfo=tz)
    return local.astimezone(datetime.UTC).astimezone(tz).replace(tzinfo=None) == (
        local.replace(tzinfo=None)
    )


def day_picks(
    person, *, whole=False
) -> dict[datetime.date, tuple[datetime.time, datetime.time] | None]:
    """The person's days as the form shows them: a day with one window that is not the whole
    day gets its from-to times, a day of the whole-day window ``None``; several windows on a
    day read as from the first start to the last end. ``whole``: :func:`whole_day_hours`, when
    the caller read it once for many people."""
    tournament = person.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    if whole is False:
        whole = whole_day_hours(tournament)
    return _picks_for_rows(person.availability.all(), tz, whole)


def _picks_for_rows(rows, tz, whole):
    # A window past midnight counts on each day it touches, cut at the midnights.
    by_day: dict[datetime.date, list] = {}
    for row in rows:
        for day, segment in _day_segments(row.starts_at, row.ends_at, tz):
            by_day.setdefault(day, []).append(segment)
    picks = {}
    for day, rows in sorted(by_day.items()):
        start = min(r[0] for r in rows)
        end = max(r[1] for r in rows)
        times = (start.time(), end.time() if end.date() == day else _MIDNIGHT_CLIP)
        full_day = (
            times == whole if whole is not None else end - start >= datetime.timedelta(days=1)
        )
        picks[day] = None if full_day else times
    return picks


def _day_segments(starts_at, ends_at, tz):
    """``[(day, (start, end))]``: the window cut at local midnights, in ``tz``."""
    start, end = starts_at.astimezone(tz), ends_at.astimezone(tz)
    segments = []
    day = start.date()
    while True:
        midnight = datetime.datetime.combine(
            day + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
        )
        segments.append(
            (
                day,
                (
                    max(start, datetime.datetime.combine(day, datetime.time(), tzinfo=tz)),
                    min(end, midnight),
                ),
            )
        )
        if end <= midnight:
            return segments
        day += datetime.timedelta(days=1)


def _picked_windows(tournament, picks, bounds, rows):
    """The edited days' picks, keeping midnight where the form displays it as 23:59."""
    whole = whole_day_hours(tournament)
    previous_picks = _picks_for_rows(rows, zoneinfo.ZoneInfo(tournament.timezone), whole)
    for day, pick in picks.items():
        if day not in bounds:
            continue
        start, end = day_window(tournament, day, pick, whole=whole)
        _, midnight = bounds[day]
        previous = previous_picks.get(day)
        if (
            pick is not None
            and pick[1] == _MIDNIGHT_CLIP
            and previous is not None
            and previous[1] == _MIDNIGHT_CLIP
            and any(row.starts_at < midnight <= row.ends_at for row in rows)
        ):
            end = midnight
        yield start, end


def _outside_days(window, day_bounds):
    """The portions of a window outside the edited days, in order."""
    start, end = window
    remaining = []
    for day_start, day_end in day_bounds:
        if start < day_end and end > day_start:
            if start < day_start:
                remaining.append((start, day_start))
            start = day_end
    if start < end:
        remaining.append((start, end))
    return remaining


def _day_edits(person, picks, days):
    """The unchanged windows, rows to delete and windows to create for a day edit."""
    tournament = person.tournament
    bounds = {day: day_window(tournament, day, None) for day in sorted(set(days))}
    rows = list(person.availability.all())
    wanted = set(_picked_windows(tournament, picks, bounds, rows))
    kept, remove, remnants = [], [], set()
    for row in rows:
        window = (row.starts_at, row.ends_at)
        remaining = _outside_days(window, bounds.values())
        if window in wanted or remaining == [window]:
            kept.append(window)
            wanted.discard(window)
        else:
            remove.append(row)
            remnants.update(remaining)
    # A match spanning midnight needs one covering row, even when both days were replaced.
    crossed_midnights = {
        midnight
        for day_bounds in bounds.values()
        for midnight in day_bounds
        if any(row.starts_at < midnight < row.ends_at for row in remove)
    }
    adjoining = {window for window in wanted if crossed_midnights.intersection(window)}
    if adjoining:
        wanted -= adjoining
        remnants = set(merge(remnants | adjoining))
    # An edit at either end of the days can leave a piece entirely outside them.
    if remnants:
        tournament_start, tournament_end = _availability_bounds(tournament)
        remnants = {
            (start, end)
            for start, end in remnants
            if start < tournament_end and end > tournament_start
        }
    return kept, remove, sorted((wanted | remnants) - set(kept))


def save_days(person, picks, *, days=None) -> None:
    """Replace availability on the selected days, keeping the hours on other days."""
    from core.calendar.hours import availability_days
    from core.people.models import PersonAvailability

    if days is None:
        days = availability_days(person.tournament)
    if not days:
        return
    _, remove, add = _day_edits(person, picks, days)
    for row in remove:
        row.delete()
    for starts_at, ends_at in add:
        PersonAvailability.objects.create(person=person, starts_at=starts_at, ends_at=ends_at)


def crossing_days(person, days) -> set[datetime.date]:
    """The requested days touched by a window spanning midnight, for self-service applications.

    A window ending at midnight does not touch the next day.
    """
    tz = zoneinfo.ZoneInfo(person.tournament.timezone)
    crossing = set()
    for row in person.availability.all():
        segments = _day_segments(row.starts_at, row.ends_at, tz)
        if len(segments) > 1:
            crossing.update(day for day, _ in segments)
    return crossing & set(days)


def wanted_windows(person, picks, days) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """The person's windows after saving the requested day edits."""
    kept, _, add = _day_edits(person, picks, days)
    return [*kept, *add]


def _hours_change(person, picks, days):
    """``(referee, data, current)`` for saving ``picks`` on ``days``: the person's referee
    add-on with their windows as stored and as they would be; ``None`` for no referee."""
    from core.referees.csv_import import current_data, windows_to_iso
    from soccer.models import Referee

    referee = Referee.objects.filter(person=person).select_related("person").first()
    if referee is None:
        return None
    current = current_data(referee)
    data = {**current, "windows": windows_to_iso(wanted_windows(person, picks, days))}
    return referee, data, current


def availability_problems(person, picks, days) -> list[str]:
    """The scheduled match assignments that saving ``picks`` on ``days`` would leave outside the
    person's hours, as messages (empty when safe, or when they are no referee). Counts only
    problems the change creates: one assignment already outside the hours is not reported. The
    one check the application, the person page and the referee CSV import share
    (``core.referees.csv_import.assignment_problems``)."""
    from core.referees.csv_import import assignment_problems

    change = _hours_change(person, picks, days)
    return assignment_problems(*change) if change else []


def uncovered_assignments(person, picks, days) -> list:
    """The ``MatchReferee`` rows behind :func:`availability_problems`."""
    from core.referees.csv_import import broken_assignments

    change = _hours_change(person, picks, days)
    return broken_assignments(*change) if change else []


def availability_blocks(person, picks, days) -> tuple[set[datetime.date], list[str]]:
    """What stops a self-service application save, as ``(crossing, problems)``.

    Leave windows that run past midnight to staff and check the remaining days together
    for changes that would leave an assigned match uncovered.
    """
    crossing = crossing_days(person, days)
    rest = set(days) - crossing
    return crossing, availability_problems(person, picks, rest) if rest else []


def availability_lines(picks) -> list[str]:
    """``["Sat 14 Mar: whole day", "Sun 15 Mar: 10:00-14:00"]`` for :func:`day_picks`."""
    from core.calendar.hours import day_label

    return [
        f"{day_label(day)}: "
        + ("whole day" if times is None else f"{times[0]:%H:%M}-{times[1]:%H:%M}")
        for day, times in picks.items()
    ]
