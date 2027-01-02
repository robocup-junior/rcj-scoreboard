"""The hours of a table: stored windows when a day is decided, else the live default (P-C7).

The rule, in one place (FIELDS-3 b):

* A day is **decided** for a table when it has a ``FieldHoursDay`` mark or any stored
  ``FieldAvailability`` window. A decided day's hours are exactly its stored windows; a mark
  with no windows is a closed day.
* Any other day follows the **default**: the union of the daily windows
  (``League.time_window()``, which falls back to the tournament's) of the leagues that may use
  the table (``Field.usable_by``: the leagues the table lists, or every league when it lists
  none). With no league at all it is the tournament's window. Overlapping or touching windows
  are merged.
* **Placement clip.** A match of league L is only placed inside
  ``effective_windows(table, day) ∩ league_window(L, day)``; a table painted open beyond every
  league's hours therefore never widens a league. A league without any hours is not clipped.

Times are naive wall-clock ``datetime.time`` values in the tournament's time zone, like
``FieldAvailability``. ``TournamentHours`` reads a whole tournament in four queries for the
pages and the scheduler; ``effective_windows`` is the one-off form.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from functools import cached_property
from typing import NamedTuple

from django.utils.formats import date_format
from django.utils.translation import pgettext

from core.calendar.availability import Window, digest, intersect_windows, merge

#: The one default daily playing time (LF-03): 09:00 to 17:00.
DEFAULT_DAY_START = datetime.time(9, 0)
DEFAULT_DAY_END = datetime.time(17, 0)

#: ``None`` = no limit (the league has no hours and neither has its tournament).
LeagueWindow = list[Window] | None


def league_window(league, day: datetime.date | None = None) -> LeagueWindow:
    """The league's playing window on ``day``: its own daily hours, else the tournament's, else
    ``None`` (no limit). There are no per-day league hours yet, so ``day`` is for the day they
    will arrive."""
    window = league.time_window()
    return None if window is None else [(window.starts_at, window.ends_at)]


def tournament_days(tournament) -> list[datetime.date]:
    n = (tournament.end_date - tournament.start_date).days + 1
    return [tournament.start_date + datetime.timedelta(days=i) for i in range(n)]


def availability_days(tournament) -> list[datetime.date]:
    """The days volunteers give their availability for: the tournament's days and the
    organizers' days before (set-up) and after (tear-down) it."""
    first = tournament.start_date - datetime.timedelta(days=tournament.availability_days_before)
    n = (tournament.end_date - first).days + 1 + tournament.availability_days_after
    return [first + datetime.timedelta(days=i) for i in range(n)]


def move_text(old: datetime.datetime, new: datetime.datetime) -> str:
    """A move on the clock of the datetimes' zone: "Sat 09:00 → 09:30 CET", with the new
    weekday when the day changes and both zones when the move crosses a summer-time change."""
    before = (
        date_format(old, pgettext("date format", "D H:i"))
        if old.tzname() == new.tzname()
        else day_time(old)
    )
    after = f"{new:%H:%M %Z}" if old.date() == new.date() else day_time(new)
    return f"{before} → {after}"


def day_time(moment: datetime.datetime) -> str:
    """``Sat 09:30 CET``, on the clock of the datetime's zone."""
    return date_format(moment, pgettext("date format", "D H:i T"))


def date_time(moment: datetime.datetime) -> str:
    """``Sat 14 Mar 09:30 CET``, on the clock of the datetime's zone."""
    return date_format(moment, pgettext("date format", "D j M H:i T"))


def day_label(day: datetime.date) -> str:
    """``Sat 14 Mar``: a tournament day as the volunteer pages name it."""
    return date_format(day, pgettext("date format", "D j M"))


class TournamentHours:
    """The hours of the tables of one tournament (or of ``fields``), read once."""

    def __init__(self, tournament, fields=None, *, leagues=None):
        """``fields`` default to the tournament's soccer fields; pass ``leagues`` (the
        tournament's, already loaded) and fields that prefetched ``leagues`` to read the hours
        in two queries."""
        from core.models import Field, League
        from soccer.models import FieldAvailability, FieldHoursDay

        self.tournament = tournament
        self.fields = list(
            tournament.fields.filter(group=Field.Group.SOCCER) if fields is None else fields
        )
        ids = [f.pk for f in self.fields]
        self.leagues = {
            lg.pk: lg
            for lg in (League.objects.filter(tournament=tournament) if leagues is None else leagues)
        }
        for league in self.leagues.values():
            # A league's own hours fall back to the tournament's: no query per league.
            league.tournament = tournament
        listed = defaultdict(set)
        unloaded = []
        for field in self.fields:
            cache = getattr(field, "_prefetched_objects_cache", {})
            if "leagues" in cache:
                listed[field.pk] = {lg.pk for lg in cache["leagues"]}
            else:
                unloaded.append(field.pk)
        if unloaded:
            for field_id, league_id in Field.leagues.through.objects.filter(
                field_id__in=unloaded
            ).values_list("field_id", "league_id"):
                listed[field_id].add(league_id)
        self._listed = listed
        self._rows: dict[tuple[int, datetime.date], list[Window]] = defaultdict(list)
        for field_id, day, start, end in FieldAvailability.objects.filter(
            field_id__in=ids
        ).values_list("field_id", "date", "starts_at", "ends_at"):
            self._rows[(field_id, day)].append((start, end))
        self._marks = set(
            FieldHoursDay.objects.filter(field_id__in=ids).values_list("field_id", "date")
        )

    # -- the three parts of the rule ---------------------------------------------------

    def decided(self, field, day) -> bool:
        return (field.pk, day) in self._marks or (field.pk, day) in self._rows

    def decided_days(self, field) -> set[datetime.date]:
        return {d for f, d in self._rows if f == field.pk} | {
            d for f, d in self._marks if f == field.pk
        }

    def league_ids(self, field) -> list[int]:
        """The leagues that may use ``field`` (``Field.usable_by``, per field): its listed ones,
        else every league playing in its group (none for rooms and other locations)."""
        from core.models import Field

        listed = self._listed.get(field.pk)
        if listed:
            return sorted(listed)
        return sorted(pk for pk, lg in self.leagues.items() if Field.group_for(lg) == field.group)

    def default(self, field, day) -> list[Window]:
        if not self.tournament.start_date <= day <= self.tournament.end_date:
            return []  # the default only exists on the tournament's own days
        leagues = [self.leagues[pk] for pk in self.league_ids(field)]
        if not leagues:
            window = self.tournament.time_window()
            return [] if window is None else [(window.starts_at, window.ends_at)]
        spans = []
        for league in leagues:
            spans += league_window(league, day) or []
        return merge(spans)

    def windows(self, field, day) -> list[Window]:
        """The hours of ``field`` on ``day``."""
        if self.decided(field, day):
            return merge(self._rows.get((field.pk, day), []))
        return self.default(field, day)

    def placement(self, field, league, day) -> list[Window]:
        """Where a match of ``league`` may be placed on ``field`` on ``day``."""
        windows = self.windows(field, day)
        limit = league_window(league, day)
        return windows if limit is None else intersect_windows(windows, limit)

    def digest(self, field) -> str:
        """A stable hash of the hours of ``field`` on every tournament day (and decided day
        outside them): what the page showed, so a paint on stale hours is refused."""
        days = {*tournament_days(self.tournament)}
        days |= self.decided_days(field)
        rows = [
            _Row(day, start, end) for day in sorted(days) for start, end in self.windows(field, day)
        ]
        return digest(rows)

    @cached_property
    def cuts(self):
        """``{day: [HoursCut]}``: the ceremonies that cut the tables' hours (one query, read
        when first asked)."""
        from core.setup.breaks import hours_cuts

        return hours_cuts(self.tournament)

    def cut_reasons(self, day, opens: datetime.time | None, closes: datetime.time | None) -> str:
        """Why hours on ``day`` that open at ``opens`` and close at ``closes`` open late or close
        early: the ceremony that cut them there, as sentences (SSC-039); ``""`` when none did.
        With no hours left that day (``None``), every ceremony that cut them is the reason."""
        return " ".join(
            cut.reason
            for cut in self.cuts.get(day, ())
            if opens is None or cut.at == (opens if cut.after else closes)
        )


class _Row(NamedTuple):
    date: datetime.date
    starts_at: datetime.time
    ends_at: datetime.time


def effective_windows(field, day: datetime.date, *, hours: TournamentHours | None = None):
    """The hours of ``field`` on ``day`` (four queries; pass ``hours`` to reuse a reading)."""
    hours = hours or TournamentHours(field.tournament, [field])
    return hours.windows(field, day)


def first_open(tournament, tables, day: datetime.date) -> datetime.time | None:
    """The earliest opening of ``tables`` on ``day`` (their effective hours), or ``None`` when
    no table is given or none is open that day: the place a new item starts from."""
    tables = list(tables)
    if not tables:
        return None
    hours = TournamentHours(tournament, tables)
    starts = [start for table in tables for start, _end in hours.windows(table, day)]
    return min(starts) if starts else None
