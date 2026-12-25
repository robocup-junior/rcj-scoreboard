"""Read-only scan of a tournament's stored schedule for conflicts.

``detect`` lists what is wrong right now: overlaps on a field, for a team or for a referee,
a team with less than its rest between matches, a match in a blocked period (an error) or a
soft one (a warning), a pending match before its feeders. A confirmed warning or a shift that
left a problem flagged stores such rows, so the displays use this rather than assuming a clean
schedule. What a proposed placement runs into is ``soccer.schedule.slot_checks``.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.calendar.hours import TournamentHours
from core.team_events.models import AVOID, TRY_TO_AVOID
from core.team_events.service import event_spans, labelled_events
from soccer.models import Match
from soccer.schedule import warnings as registry
from soccer.schedule.dependencies import feeder_breaks
from soccer.schedule.occupancy import overlapping, team_clash
from soccer.schedule.slot_checks import closed_notice
from soccer.schedule.timing import match_span, rest_gap
from soccer.schedule.warnings import (
    BEFORE_FEEDERS,
    BLOCKED_PERIOD,
    FIELD_EVENT_OVERLAP,
    FIELD_OVERLAP,
    OUTSIDE_WINDOW,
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

    @property
    def severity(self) -> str:
        """``"warning"`` for a soft block or an event in the match's way (avoided, allowed), else
        ``"error"``."""
        return "warning" if self.kind in WARNING_KINDS else "error"


def _timed(matches):
    """``matches`` with a time, with what ``match_span`` and the rest rule read."""
    return (
        matches.filter(scheduled_start__isnull=False, is_bye=False)
        .with_timing()
        .order_by("scheduled_start", "pk")
    )


def _team_ids(match) -> set[int]:
    return {match.home_team_id, match.away_team_id} - {None}


def _close_pairs(matches, keys_of) -> list[tuple[Match, Match, str]]:
    """``(earlier, later, clash)`` for the ``matches`` (in start order) that share one of
    ``keys_of(match)`` and overlap (``TEAM_OVERLAP``) or have less than the rest rule between
    them (``TEAM_REST``), in the order of ``matches``. A pair is listed once."""
    if not matches:
        return []
    gap = rest_gap(matches[0].stage.league)
    spans = [match_span(match) for match in matches]
    groups: dict[object, list[int]] = {}
    for index, match in enumerate(matches):
        for key in keys_of(match):
            groups.setdefault(key, []).append(index)
    found = {}
    for rows in groups.values():
        for position, first in enumerate(rows):
            for second in rows[position + 1 :]:
                clash = team_clash(spans[first], spans[second], gap)
                if clash is None:
                    break  # the later ones start later still
                found[first, second] = clash
    return [(matches[i], matches[j], clash) for (i, j), clash in sorted(found.items())]


def detect(tournament, stage=None) -> list[Problem]:
    """Every problem in the tournament's scheduled, unplayed and played matches with a time.

    ``stage`` keeps only the problems that involve one of its matches.
    """
    matches = list(
        _timed(
            Match.objects.filter(stage__league__tournament=tournament).holding_a_slot()
        ).prefetch_related("match_referees", "field__availability")
    )

    def referee_ids(match):
        return {row.referee_id for row in match.match_referees.all()}

    def shared(match):
        """What a match holds: its table, its teams and its referees."""
        return (
            ([("field", match.field_id)] if match.field_id is not None else [])
            + [("team", team_id) for team_id in _team_ids(match)]
            + [("referee", referee_id) for referee_id in referee_ids(match)]
        )

    problems: list[Problem] = []

    def add(kind, match, other=None):
        problems.append(Problem(kind, match, other, registry.detail(kind)))

    for first, second, clash in _close_pairs(matches, shared):
        if clash == TEAM_REST:
            if _team_ids(first) & _team_ids(second):
                add(TEAM_REST, second, first)
            continue
        if first.field_id is not None and first.field_id == second.field_id:
            add(FIELD_OVERLAP, first, second)
        if _team_ids(first) & _team_ids(second):
            add(TEAM_OVERLAP, first, second)
        if referee_ids(first) & referee_ids(second):
            add(REFEREE_OVERLAP, first, second)
    for match, _notice in _closed(tournament, matches):
        add(OUTSIDE_WINDOW, match)
    problems += _event_overlaps(tournament, matches)
    problems += _blocked(tournament, matches)
    for match, feeder in feeder_breaks(matches):
        add(BEFORE_FEEDERS, match, feeder)
    return [
        p
        for p in problems
        if stage is None or stage.pk in (p.match.stage_id, p.other and p.other.stage_id)
    ]


def outside_hours(tournament, matches=None) -> list[tuple[Match, str]]:
    """``(match, notice)`` for each match still to be played whose table is closed for part of
    its slot: the calendar flags it and the to-do list asks to move it. The notice is the hand
    edit's (``slot_checks.closed_notice``). ``matches`` (with ``field`` and ``stage__league``
    loaded) default to the tournament's."""
    if matches is None:
        matches = _timed(
            Match.objects.filter(
                stage__league__tournament=tournament, status=Match.Status.SCHEDULED
            )
        ).select_related("field")
    return _closed(
        tournament,
        [m for m in matches if m.status == Match.Status.SCHEDULED and m.scheduled_start],
    )


def _closed(tournament, matches) -> list[tuple[Match, str]]:
    """``(match, notice)`` per match on a table whose hours do not hold its whole slot."""
    placed = [match for match in matches if match.field is not None]
    if not placed:
        return []
    hours = TournamentHours(tournament, {m.field_id: m.field for m in placed}.values())
    found = []
    for match in placed:
        start, end = match_span(match)
        if notice := closed_notice(hours, match.field, match.stage.league, start, end):
            found.append((match, notice))
    return found


def _event_overlaps(tournament, matches) -> list[Problem]:
    """A match at the same time as a team event of one of its teams, or on a table an event holds."""
    team_spans = event_spans(tournament, "team")
    field_spans = event_spans(tournament, "field")
    found = []
    for match in matches:
        start, end = match_span(match)
        # An event for both teams of the match is one problem, not two.
        of_teams = dict.fromkeys(
            span
            for team_id in (match.home_team_id, match.away_team_id)
            for span in overlapping(start, end, team_spans.get(team_id, ()))
        )
        on_field = overlapping(start, end, field_spans.get(match.field_id, ()))
        for kind, spans in ((TEAM_EVENT_OVERLAP, of_teams), (FIELD_EVENT_OVERLAP, on_field)):
            for _start, _end, name in spans:
                found.append(Problem(kind, match, None, registry.detail(kind, label=name)))
    return found


def _blocked(tournament, matches) -> list[Problem]:
    rows = [
        (kind, block, league_id)
        for kind, scheduling in ((BLOCKED_PERIOD, AVOID), (SOFT_BLOCK, TRY_TO_AVOID))
        for block, league_id in labelled_events(tournament, scheduling)
    ]
    found = []
    for match in matches:
        start, end = match_span(match)
        for kind, block, league_id in rows:
            applies = league_id is None or league_id == match.stage.league_id
            if applies and start < block.ends_at and block.starts_at < end:
                detail = registry.detail(kind, label=block.name)
                found.append(Problem(kind, match, None, detail, block_id=block.pk))
    return found


def team_clashes(tournament) -> list[Problem]:
    """A team in two matches at once (``TEAM_OVERLAP``) or with less than its rest between them
    (``TEAM_REST``): one problem per pair, on the later match, with the earlier as ``other``.

    Only matches still to be played count: a finished one cannot be moved. Cheaper than
    ``detect``, for the clash notices and the to-do list (``soccer.schedule.clash_notices``).
    """
    matches = list(
        _timed(
            Match.objects.filter(
                stage__league__tournament=tournament, status=Match.Status.SCHEDULED
            )
        )
    )
    return [
        Problem(clash, later, earlier, registry.detail(clash))
        for earlier, later, clash in _close_pairs(matches, _team_ids)
    ]
