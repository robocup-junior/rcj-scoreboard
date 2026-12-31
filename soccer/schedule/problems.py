"""Read-only scan of a tournament's stored schedule for conflicts (#388).

``detect`` lists what is wrong right now: overlaps on a field, for a team or for a referee,
a team with less than its rest between matches, a match in a blocked period (an error) or a soft one (a warning), a pending
match before its feeders. Hand edits (confirmed warnings) and "leave flagged" ripple
choices can leave such rows in a schedule, so the displays use this rather than assuming
a clean schedule.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from itertools import combinations

from core.calendar.availability import covers
from core.calendar.busy import holding_matches
from core.calendar.hours import TournamentHours, tournament_days
from core.models import PersonAvailability, tournament_tz
from core.team_events.models import AVOID, TRY_TO_AVOID
from core.team_events.service import field_event_spans, labelled_events, team_event_spans
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match, Referee
from soccer.schedule import warnings as registry
from soccer.schedule.timing import effective_match_duration, rest_gap
from soccer.schedule.warnings import (
    BEFORE_FEEDERS,
    BLOCKED_PERIOD,
    FIELD_EVENT_OVERLAP,
    FIELD_OVERLAP,
    OUTSIDE_WINDOW,
    REFEREE_HOURS,
    REFEREE_OVERLAP,
    SOFT_BLOCK,
    TEAM_EVENT_OVERLAP,
    TEAM_OVERLAP,
    TEAM_REST,
)

#: Problems a host may live with; everything else is an error.
WARNING_KINDS = frozenset({SOFT_BLOCK, TEAM_EVENT_OVERLAP})


@dataclass(frozen=True)
class Problem:
    kind: str
    match: Match
    other: Match | None
    detail: str
    # The event block behind a BLOCKED_PERIOD / SOFT_BLOCK problem.
    block_id: int | None = None
    # When the calendar item behind a clash with one starts.
    event_start: datetime.datetime | None = None
    # The referees on both matches of a REFEREE_OVERLAP problem, or outside their hours.
    referee_ids: tuple[int, ...] = ()

    @property
    def severity(self) -> str:
        """``"warning"`` for a soft block or an event in the match's way (avoided, allowed), else
        ``"error"``."""
        return "warning" if self.kind in WARNING_KINDS else "error"


def _span(match):
    return match.scheduled_start, match.scheduled_start + effective_match_duration(match)


def end_of(match) -> datetime.datetime:
    return _span(match)[1]


def _overlap(a, b) -> bool:
    (a_start, a_end), (b_start, b_end) = _span(a), _span(b)
    return a_start < b_end and b_start < a_end


def _referee_overlap(first, second) -> Problem | None:
    """``second`` with a referee who is on ``first`` at the same time."""
    if not _overlap(first, second):
        return None
    shared = {r.referee_id for r in first.match_referees.all()} & {
        r.referee_id for r in second.match_referees.all()
    }
    if not shared:
        return None
    return Problem(
        REFEREE_OVERLAP,
        first,
        second,
        registry.detail(REFEREE_OVERLAP),
        referee_ids=tuple(sorted(shared)),
    )


def _candidate_pairs(matches) -> list[tuple[int, int]]:
    """Index pairs ``(i, j)``, ``i < j``, of matches that share a field, a team or a referee:
    the only pairs that can overlap or crowd each other, in the order ``combinations`` gave."""
    groups: dict[tuple[str, int], list[int]] = {}
    for index, match in enumerate(matches):
        if match.field_id is not None:
            groups.setdefault(("field", match.field_id), []).append(index)
        for team_id in {match.home_team_id, match.away_team_id} - {None}:
            groups.setdefault(("team", team_id), []).append(index)
        for referee_id in {row.referee_id for row in match.match_referees.all()}:
            groups.setdefault(("referee", referee_id), []).append(index)
    return sorted({pair for group in groups.values() for pair in combinations(group, 2)})


def detect(tournament, stage=None) -> list[Problem]:
    """Every problem in the tournament's scheduled, unplayed and played matches with a time.

    ``stage`` keeps only the problems that involve one of its matches.
    """
    matches = list(
        holding_matches(
            Match.objects.filter(
                stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
            )
        )
        .select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        .prefetch_related("match_referees", "field__availability")
        .order_by("scheduled_start", "pk")
    )
    problems: list[Problem] = []
    in_stage = (lambda m: m.stage_id == stage.pk) if stage is not None else (lambda m: True)
    for i, j in _candidate_pairs(matches):
        first, second = matches[i], matches[j]
        if not (in_stage(first) or in_stage(second)):
            continue
        if (
            first.field_id is not None
            and first.field_id == second.field_id
            and _overlap(first, second)
        ):
            problems.append(
                Problem(
                    FIELD_OVERLAP,
                    first,
                    second,
                    registry.detail(FIELD_OVERLAP),
                )
            )
        teams = {first.home_team_id, first.away_team_id} & {
            second.home_team_id,
            second.away_team_id,
        }
        teams.discard(None)
        if teams:
            if _overlap(first, second):
                problems.append(Problem(TEAM_OVERLAP, first, second, registry.detail(TEAM_OVERLAP)))
            else:
                gap = rest_gap(first.stage.league)
                earlier, later = sorted((first, second), key=lambda m: m.scheduled_start)
                if gap and later.scheduled_start - _span(earlier)[1] < gap:
                    problems.append(
                        Problem(
                            TEAM_REST,
                            later,
                            earlier,
                            registry.detail(TEAM_REST),
                        )
                    )
        if problem := _referee_overlap(first, second):
            problems.append(problem)
    problems += _referee_hours(matches)
    problems += _outside_window(tournament, matches)
    problems += _event_overlaps(tournament, matches)
    problems += _blocked(tournament, matches)
    problems += _before_feeders(matches)
    return [p for p in problems if in_stage(p.match) or (p.other is not None and in_stage(p.other))]


def _referee_hours(matches) -> list[Problem]:
    """The matches still to play with a referee outside their hours, each with the names."""
    found = outside_referee_hours([m for m in matches if m.status == Match.Status.SCHEDULED])
    ids = {pk for _match, pks in found for pk in pks}
    names = (
        {r.pk: r for r in Referee.objects.filter(pk__in=ids).select_related("person")}
        if ids
        else {}
    )
    return [
        Problem(
            REFEREE_HOURS,
            match,
            None,
            " ".join(registry.detail(REFEREE_HOURS, referee=names[pk]) for pk in pks),
            referee_ids=tuple(pks),
        )
        for match, pks in found
    ]


def outside_referee_hours(matches, *, newly=False) -> list[tuple[Match, list[int]]]:
    """``(match, referee ids)`` for each of ``matches`` (with a time and their
    ``match_referees``) that the hours of a referee on it do not cover. One query.

    A referee without any hours is left out, unless their hours covered the match when they were
    assigned. ``newly``: only those referees, so what somebody assigned outside the hours on
    purpose is not listed."""
    rows = [
        (match, [r for r in match.match_referees.all() if r.hours_covered or not newly])
        for match in matches
    ]
    ids = {r.referee_id for _match, referees in rows for r in referees}
    if not ids:
        return []
    hours: dict[int, list] = {}
    for pk, start, end in PersonAvailability.objects.filter(person__referee__in=ids).values_list(
        "person__referee", "starts_at", "ends_at"
    ):
        hours.setdefault(pk, []).append((start, end))
    found = []
    for match, referees in rows:
        outside = [
            r.referee_id
            for r in referees
            if (r.hours_covered or r.referee_id in hours)
            and not covers(hours.get(r.referee_id, ()), *_span(match))
        ]
        if outside:
            found.append((match, outside))
    return found


def _outside_window(tournament, matches) -> list[Problem]:
    return [
        Problem(OUTSIDE_WINDOW, match, None, registry.detail(OUTSIDE_WINDOW))
        for match, _notice in _outside_hours(tournament, matches)
    ]


def outside_hours(tournament, matches=None) -> list[tuple[Match, str]]:
    """``(match, notice)`` for each match still to be played whose table is closed for part of
    its slot (SSC-038): the calendar flags it and the to-do list asks to move it. The notice is the
    hand edit's ``OUTSIDE_WINDOW`` sentence with the table's hours that day and why they open late
    or close early. ``matches`` (with ``field`` and ``stage__league`` loaded) default to the
    tournament's."""
    if matches is None:
        matches = matches_to_play(tournament)
    todo = [
        m
        for m in matches
        if m.status == Match.Status.SCHEDULED and m.scheduled_start and m.field_id
    ]
    return _outside_hours(tournament, todo)


def _outside_hours(tournament, matches) -> list[tuple[Match, str]]:
    """``(match, notice)`` per match on a table whose hours do not hold the whole slot.

    The hours are the table's effective hours (``core.calendar.hours``) inside the match league's own
    hours (the placement clip). A table with no hours at all (no windows, no league hours) is
    "unconfigured" and allowed (hand-scheduled), as in ``placement_problems``.
    """
    from soccer.schedule.slot_checks import open_hours_hint

    tz = tournament_tz(tournament)
    placed = [m for m in matches if m.field is not None]
    if not placed:
        return []
    hours = TournamentHours(tournament, {m.field_id: m.field for m in placed}.values())
    days = tournament_days(tournament)
    found = []
    for match in placed:
        if not any(
            hours.decided(match.field, day) or hours.windows(match.field, day) for day in days
        ):
            continue
        windows = [
            (
                datetime.datetime.combine(day, a, tzinfo=tz),
                datetime.datetime.combine(day, b, tzinfo=tz),
            )
            for day in days
            for a, b in hours.placement(match.field, match.stage.league, day)
        ]
        start, end = _span(match)
        if not any(ws <= start and end <= we for ws, we in windows):
            notice = registry.sentence(OUTSIDE_WINDOW) + open_hours_hint(
                hours, match.field, windows, start
            )
            found.append((match, notice))
    return found


def _event_overlaps(tournament, matches, *, include_try=True) -> list[Problem]:
    """A match at the same time as a team event of one of its teams, or on a table an event holds."""
    team_spans = team_event_spans(tournament, include_try=include_try)
    field_spans = field_event_spans(tournament, include_try=include_try)
    found = []
    for match in matches:
        start, end = _span(match)
        seen = set()  # an event for both teams of the match is one problem, not two
        for team_id in (match.home_team_id, match.away_team_id):
            for e_start, e_end, name in team_spans.get(team_id, []):
                if start < e_end and e_start < end:
                    if (e_start, e_end, name) in seen:
                        continue
                    seen.add((e_start, e_end, name))
                    found.append(
                        Problem(
                            TEAM_EVENT_OVERLAP,
                            match,
                            None,
                            registry.detail(TEAM_EVENT_OVERLAP, label=name),
                            event_start=e_start,
                        )
                    )
        for e_start, e_end, name in field_spans.get(match.field_id, []):
            if start < e_end and e_start < end:
                found.append(
                    Problem(
                        FIELD_EVENT_OVERLAP,
                        match,
                        None,
                        registry.detail(FIELD_EVENT_OVERLAP, label=name),
                        event_start=e_start,
                    )
                )
    return found


def _blocked(tournament, matches, *, include_try=True) -> list[Problem]:
    rows = [(e, lg, False) for e, lg in labelled_events(tournament, AVOID)]
    if include_try:
        rows += [(e, lg, True) for e, lg in labelled_events(tournament, TRY_TO_AVOID)]
    found = []
    for match in matches:
        start, end = _span(match)
        for block, league_id, soft in rows:
            if league_id is not None and league_id != match.stage.league_id:
                continue
            if start < block.ends_at and block.starts_at < end:
                kind = SOFT_BLOCK if soft else BLOCKED_PERIOD
                found.append(
                    Problem(
                        kind,
                        match,
                        None,
                        registry.detail(kind, label=block.name),
                        block_id=block.pk,
                        event_start=block.starts_at,
                    )
                )
    return found


def _before_feeders(matches) -> list[Problem]:
    by_code = {m.code: m for m in matches}
    found = []
    for match in matches:
        for placeholder in (match.home_placeholder, match.away_placeholder):
            for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX):
                if placeholder.startswith(prefix):
                    feeder = by_code.get(placeholder.removeprefix(prefix))
                    if feeder is not None and match.scheduled_start < _span(feeder)[1]:
                        found.append(
                            Problem(
                                BEFORE_FEEDERS,
                                match,
                                feeder,
                                registry.detail(BEFORE_FEEDERS),
                            )
                        )
    return found


def matches_to_play(tournament) -> list[Match]:
    """The tournament's matches still to be played, with or without a time, in start order, with
    everything the checks below read of a match but its referees."""
    return list(
        Match.objects.filter(
            stage__league__tournament=tournament, status=Match.Status.SCHEDULED, is_bye=False
        )
        .select_related(
            "field",
            "stage__soccer_config",
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
        .order_by("scheduled_start", "pk")
    )


def referee_clashes(matches) -> list[Problem]:
    """A referee on two of ``matches`` at once: one problem per pair, on the later match, with the
    earlier as ``other``. ``matches`` have a time, are in start order and have their
    ``match_referees``."""
    by_referee: dict[int, list[Match]] = {}
    for match in matches:
        for row in match.match_referees.all():
            by_referee.setdefault(row.referee_id, []).append(match)
    found: dict[tuple[int, int], Problem] = {}
    for rows in by_referee.values():
        for index, earlier in enumerate(rows):
            end = end_of(earlier)
            for later in rows[index + 1 :]:
                if later.scheduled_start >= end:
                    break
                if problem := _referee_overlap(later, earlier):
                    found[(earlier.pk, later.pk)] = problem
    return sorted(found.values(), key=lambda p: (p.match.scheduled_start, p.match.pk))


def field_clashes(matches) -> list[Problem]:
    """Two of ``matches`` on one field at once: one problem per pair, on the later match, with the
    earlier as ``other``. ``matches`` have a time and are in start order."""
    by_field: dict[int, list[Match]] = {}
    for match in matches:
        if match.field_id is not None:
            by_field.setdefault(match.field_id, []).append(match)
    found = []
    for rows in by_field.values():
        for index, earlier in enumerate(rows):
            end = end_of(earlier)
            for later in rows[index + 1 :]:
                if later.scheduled_start >= end:
                    break
                found.append(Problem(FIELD_OVERLAP, later, earlier, registry.detail(FIELD_OVERLAP)))
    return sorted(found, key=lambda p: (p.match.scheduled_start, p.match.pk))


def early_starts(matches) -> list[Problem]:
    """A match that starts before one that decides its teams (``other``) has ended, by their
    planned times. Only pairs that are both in ``matches`` (with a time) are found."""
    return _before_feeders(matches)


def calendar_item_clashes(tournament, matches) -> list[Problem]:
    """A calendar item in the way of one of ``matches`` (with a time): one of a team, one on the
    match's field, or a time to avoid. Items marked "Try to avoid" are left out."""
    if not matches:
        return []
    return [
        *_event_overlaps(tournament, matches, include_try=False),
        *_blocked(tournament, matches, include_try=False),
    ]


def team_clashes(tournament, matches=None) -> list[Problem]:
    """A team in two matches at once (``TEAM_OVERLAP``) or with less than its rest between them
    (``TEAM_REST``): one problem per pair, on the later match, with the earlier as ``other``.

    Only matches still to be played count: a finished one cannot be moved.

    Cheaper than ``detect`` (it groups matches by team instead of comparing every pair), for
    the clash notices and the to-do list (``soccer.schedule.clash_notices``). ``matches`` default
    to the tournament's ``matches_to_play``.
    """
    if matches is None:
        matches = matches_to_play(tournament)
    matches = [m for m in matches if m.scheduled_start is not None]
    # No schedule settings yet: no rest rule, only overlaps. (Read through the joined rows: no
    # extra query.)
    template = (
        getattr(matches[0].stage.league.tournament, "schedule_template", None) if matches else None
    )
    gap = rest_gap(matches[0].stage.league) if template is not None else datetime.timedelta(0)
    by_team: dict[int, list[Match]] = {}
    for match in matches:
        for team_id in {match.home_team_id, match.away_team_id} - {None}:
            by_team.setdefault(team_id, []).append(match)
    found: dict[tuple[int, int], Problem] = {}
    for _team_id, rows in sorted(by_team.items()):
        for index, first in enumerate(rows):
            end = _span(first)[1]
            for second in rows[index + 1 :]:
                if second.scheduled_start >= end + gap:
                    break
                kind = TEAM_OVERLAP if second.scheduled_start < end else TEAM_REST
                # Two teams that meet twice are one clash, not two.
                found.setdefault(
                    (first.pk, second.pk), Problem(kind, second, first, registry.detail(kind))
                )
    return list(found.values())
