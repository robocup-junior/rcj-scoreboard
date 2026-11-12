"""Read-only scan of a tournament's stored schedule for conflicts (#388).

``detect`` lists what is wrong right now: overlaps on a field, for a team or for a referee,
a team with less than its rest between matches, a match in a blocked period, a pending
match before its feeders. Hand edits (confirmed warnings) and "leave flagged" ripple
choices can leave such rows in a schedule, so the displays use this rather than assuming
a clean schedule.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass
from itertools import combinations

from core.models import EventBlock
from soccer import warnings as registry
from soccer.models import Match
from soccer.scheduling import (
    RUNNERUP_PREFIX,
    WINNER_PREFIX,
    effective_match_duration,
    rest_gap,
)
from soccer.warnings import (
    BEFORE_FEEDERS,
    BLOCKED_PERIOD,
    FIELD_OVERLAP,
    OUTSIDE_WINDOW,
    REFEREE_OVERLAP,
    TEAM_OVERLAP,
    TEAM_REST,
)


@dataclass(frozen=True)
class Problem:
    kind: str
    match: Match
    other: Match | None
    detail: str


def _span(match):
    return match.scheduled_start, match.scheduled_start + effective_match_duration(match)


def _overlap(a, b) -> bool:
    (a_start, a_end), (b_start, b_end) = _span(a), _span(b)
    return a_start < b_end and b_start < a_end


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
        Match.objects.filter(
            stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
        )
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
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
        refs = {r.referee_id for r in first.match_referees.all()} & {
            r.referee_id for r in second.match_referees.all()
        }
        if refs and _overlap(first, second):
            problems.append(
                Problem(REFEREE_OVERLAP, first, second, registry.detail(REFEREE_OVERLAP))
            )
    problems += _outside_window(tournament, matches)
    problems += _blocked(tournament, matches)
    problems += _before_feeders(matches)
    return [p for p in problems if in_stage(p.match) or (p.other is not None and in_stage(p.other))]


def _outside_window(tournament, matches) -> list[Problem]:
    """A match on a field that has availability windows but not one that holds the whole slot.

    A field with no windows at all is "unconfigured" and allowed (hand-scheduled), as in
    ``placement_conflicts``.
    """
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    found = []
    for match in matches:
        if match.field is None:
            continue
        windows = [
            (
                datetime.datetime.combine(w.date, w.starts_at, tzinfo=tz),
                datetime.datetime.combine(w.date, w.ends_at, tzinfo=tz),
            )
            for w in match.field.availability.all()
        ]
        start, end = _span(match)
        if windows and not any(ws <= start and end <= we for ws, we in windows):
            found.append(Problem(OUTSIDE_WINDOW, match, None, registry.detail(OUTSIDE_WINDOW)))
    return found


def _blocked(tournament, matches) -> list[Problem]:
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    blocks = list(EventBlock.objects.filter(tournament=tournament, kind=EventBlock.Kind.BLOCKED))
    found = []
    for match in matches:
        start, end = _span(match)
        for block in blocks:
            if block.league_id not in (None, match.stage.league_id):
                continue
            b_start = datetime.datetime.combine(block.date, block.starts_at, tzinfo=tz)
            b_end = datetime.datetime.combine(block.date, block.ends_at, tzinfo=tz)
            if start < b_end and b_start < end:
                found.append(
                    Problem(
                        BLOCKED_PERIOD,
                        match,
                        None,
                        registry.detail(BLOCKED_PERIOD, label=block.name),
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


def team_overlaps(tournament) -> list[tuple[int, Match, Match]]:
    """``(team id, earlier match, later match)`` for every team that plays two matches at once.

    Only matches still to be played count: a finished one cannot be moved.

    Cheaper than ``detect`` (it groups matches by team instead of comparing every pair), for
    the to-do list.
    """
    matches = (
        Match.objects.filter(
            stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
        )
        .filter(status=Match.Status.SCHEDULED)
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "home_team",
            "away_team",
        )
        .order_by("scheduled_start", "pk")
    )
    by_team: dict[int, list[Match]] = {}
    for match in matches:
        for team_id in {match.home_team_id, match.away_team_id} - {None}:
            by_team.setdefault(team_id, []).append(match)
    found = []
    for team_id, rows in sorted(by_team.items()):
        for index, first in enumerate(rows):
            for second in rows[index + 1 :]:
                if second.scheduled_start >= _span(first)[1]:
                    break
                found.append((team_id, first, second))
    return found
