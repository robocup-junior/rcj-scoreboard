"""When a person can help: windows on ``core.PersonAvailability``, one list for everybody.

A volunteer ticks the days they can come, and for each either the whole day or a from-to time.
Referee planning, the referee calendar and the planners read these rows; nothing copies them.
"""

import datetime
import zoneinfo

from django.core.exceptions import ValidationError


def format_window(start: datetime.datetime, end: datetime.datetime, tz) -> str:
    """``start``-``end`` on ``tz``'s wall clock; the end date shows only when the day differs."""
    start, end = start.astimezone(tz), end.astimezone(tz)
    if start.date() == end.date():
        return f"{start:%Y-%m-%d %H:%M}-{end:%H:%M}"
    return f"{start:%Y-%m-%d %H:%M} - {end:%Y-%m-%d %H:%M}"


def check_window_in_tournament(tournament, starts_at, ends_at) -> None:
    """Raise ``ValidationError`` unless the window overlaps the tournament's dates."""
    t = tournament
    try:
        tz = zoneinfo.ZoneInfo(t.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValidationError(
            f"Tournament timezone {t.timezone!r} is not a valid "
            "IANA zone; cannot evaluate availability window."
        ) from exc
    window_start = datetime.datetime.combine(t.start_date, datetime.time(), tzinfo=tz)
    window_end = datetime.datetime.combine(
        t.end_date + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
    )
    if ends_at <= window_start or starts_at >= window_end:
        raise ValidationError(
            {
                "starts_at": "Availability window is fully outside the tournament's "
                f"date range [{t.start_date} .. {t.end_date}] ({t.timezone})."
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
    by_day: dict[datetime.date, list] = {}
    for row in person.availability.all():
        by_day.setdefault(row.starts_at.astimezone(tz).date(), []).append(row)
    picks = {}
    for day, rows in sorted(by_day.items()):
        start = min(r.starts_at for r in rows).astimezone(tz)
        end = max(r.ends_at for r in rows).astimezone(tz)
        times = (start.time(), end.time() if end.date() == day else datetime.time(23, 59))
        full_day = (
            times == whole if whole is not None else end - start >= datetime.timedelta(days=1)
        )
        picks[day] = None if full_day else times
    return picks


def save_days(person, picks, *, days=None) -> None:
    """Make the person's availability on ``days`` (default: every tournament day) exactly
    ``picks`` (``{day: None | (from, to)}``): a window that already says the same stays, the
    others go and come. A row that starts on another day is left alone."""
    from core.calendar.hours import tournament_days
    from core.people.models import PersonAvailability

    tournament = person.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    days = set(tournament_days(tournament) if days is None else days)
    whole = whole_day_hours(tournament)
    wanted = {
        day_window(tournament, day, pick, whole=whole) for day, pick in picks.items() if day in days
    }
    for row in person.availability.all():
        if row.starts_at.astimezone(tz).date() not in days:
            continue
        if (row.starts_at, row.ends_at) in wanted:
            wanted.discard((row.starts_at, row.ends_at))
        else:
            row.delete()
    for starts_at, ends_at in sorted(wanted):
        PersonAvailability.objects.create(person=person, starts_at=starts_at, ends_at=ends_at)


def crossing_days(person, days) -> set[datetime.date]:
    """The ``days`` that hold a window running past midnight (it starts that day and ends after
    the next midnight; a whole calendar day, to midnight itself, does not). :func:`save_days`
    rewrites a day by its start date and would lose the hours after midnight, so a save that
    would rewrite such a day is refused (the calendar and the CSV import can make them)."""
    tz = zoneinfo.ZoneInfo(person.tournament.timezone)
    crossing = set()
    for row in person.availability.all():
        start = row.starts_at.astimezone(tz)
        midnight = datetime.datetime.combine(
            start.date() + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
        )
        if start.date() in days and row.ends_at > midnight:
            crossing.add(start.date())
    return crossing


def wanted_windows(person, picks, days) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """The person's windows after :func:`save_days` of ``picks`` on ``days``: the rows that
    start on other days stay, the ``days`` take the picks."""
    tournament = person.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    days = set(days)
    whole = whole_day_hours(tournament)
    kept = [
        (row.starts_at, row.ends_at)
        for row in person.availability.all()
        if row.starts_at.astimezone(tz).date() not in days
    ]
    new = [
        day_window(tournament, day, pick, whole=whole) for day, pick in picks.items() if day in days
    ]
    return [*kept, *new]


def availability_problems(person, picks, days) -> list[str]:
    """The scheduled match assignments that saving ``picks`` on ``days`` would leave outside the
    person's hours, as messages (empty when safe, or when they are no referee). Counts only
    problems the change creates: one assignment already outside the hours is not reported. The
    one check the application, the person page and the referee CSV import share
    (``core.referees.csv_import.assignment_problems``)."""
    from core.referees.csv_import import assignment_problems, current_data, windows_to_iso
    from soccer.models import Referee

    referee = Referee.objects.filter(person=person).select_related("person").first()
    if referee is None:
        return []
    current = current_data(referee)
    data = {**current, "windows": windows_to_iso(wanted_windows(person, picks, days))}
    return assignment_problems(referee, data, current)


def availability_lines(picks) -> list[str]:
    """``["Sat 14 Mar: whole day", "Sun 15 Mar: 10:00-14:00"]`` for :func:`day_picks`."""
    from core.calendar.hours import day_label

    return [
        f"{day_label(day)}: "
        + ("whole day" if times is None else f"{times[0]:%H:%M}-{times[1]:%H:%M}")
        for day, times in picks.items()
    ]
