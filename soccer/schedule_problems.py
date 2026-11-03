"""Read-only scan of a tournament's stored schedule for conflicts (#388).

``detect`` lists what is wrong right now: overlaps on a field, for a team or for a referee,
a team with less than its rest between matches, a match in a blocked period (an error) or a soft one (a warning), a pending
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
from core.team_events import field_event_spans, team_event_spans
from soccer.models import Match
from soccer.scheduling import (
    RUNNERUP_PREFIX,
    WINNER_PREFIX,
    effective_match_duration,
    rest_gap,
)

FIELD_OVERLAP = "field_overlap"
TEAM_OVERLAP = "team_overlap"
TEAM_REST = "team_rest"
REFEREE_OVERLAP = "referee_overlap"
BLOCKED_PERIOD = "blocked_period"
BEFORE_FEEDERS = "before_feeders"
OUTSIDE_WINDOW = "outside_window"
TEAM_EVENT_OVERLAP = "team_event_overlap"
FIELD_EVENT_OVERLAP = "field_event_overlap"
SOFT_BLOCK = "soft_block"

#: Problems a host may live with; everything else is an error.
WARNING_KINDS = frozenset({SOFT_BLOCK})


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
        """``"warning"`` for a soft block (avoided, allowed), else ``"error"``."""
        return "warning" if self.kind in WARNING_KINDS else "error"


def _span(match):
    return match.scheduled_start, match.scheduled_start + effective_match_duration(match)


def _overlap(a, b) -> bool:
    (a_start, a_end), (b_start, b_end) = _span(a), _span(b)
    return a_start < b_end and b_start < a_end


def detect(tournament) -> list[Problem]:
    """Every problem in the tournament's scheduled, unplayed and played matches with a time."""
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
    for first, second in combinations(matches, 2):
        if (
            first.field_id is not None
            and first.field_id == second.field_id
            and _overlap(first, second)
        ):
            problems.append(Problem(FIELD_OVERLAP, first, second, "same field, overlapping times"))
        teams = {first.home_team_id, first.away_team_id} & {
            second.home_team_id,
            second.away_team_id,
        }
        teams.discard(None)
        if teams:
            if _overlap(first, second):
                problems.append(Problem(TEAM_OVERLAP, first, second, "a team plays both at once"))
            else:
                gap = rest_gap(first.stage.league)
                earlier, later = sorted((first, second), key=lambda m: m.scheduled_start)
                if gap and later.scheduled_start - _span(earlier)[1] < gap:
                    problems.append(
                        Problem(TEAM_REST, later, earlier, "less than the rest between matches")
                    )
        refs = {r.referee_id for r in first.match_referees.all()} & {
            r.referee_id for r in second.match_referees.all()
        }
        if refs and _overlap(first, second):
            problems.append(Problem(REFEREE_OVERLAP, first, second, "a referee is on both at once"))
    problems += _outside_window(tournament, matches)
    problems += _event_overlaps(tournament, matches)
    problems += _blocked(tournament, matches)
    problems += _before_feeders(matches)
    return problems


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
            found.append(
                Problem(OUTSIDE_WINDOW, match, None, "not inside a field availability window")
            )
    return found


def _event_overlaps(tournament, matches) -> list[Problem]:
    """A match at the same time as a team event of one of its teams, or on a table an event holds."""
    team_spans = team_event_spans(tournament)
    field_spans = field_event_spans(tournament)
    found = []
    for match in matches:
        start, end = _span(match)
        for team_id in (match.home_team_id, match.away_team_id):
            for e_start, e_end, name in team_spans.get(team_id, []):
                if start < e_end and e_start < end:
                    found.append(Problem(TEAM_EVENT_OVERLAP, match, None, name))
        for e_start, e_end, name in field_spans.get(match.field_id, []):
            if start < e_end and e_start < end:
                found.append(Problem(FIELD_EVENT_OVERLAP, match, None, name))
    return found


def detect_for_blocks(tournament, block_ids) -> list[Problem]:
    """Blocked-period and soft-block problems for just these blocks: what a sync that adds or
    moves blocks must list. Reads only the matches on the blocks' days."""
    block_ids = list(block_ids)
    if not block_ids:
        return []
    days = {
        block.date for block in EventBlock.objects.filter(pk__in=block_ids, tournament=tournament)
    }
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    low = datetime.datetime.combine(min(days), datetime.time.min, tzinfo=tz)
    high = datetime.datetime.combine(
        max(days) + datetime.timedelta(days=2), datetime.time.min, tzinfo=tz
    )
    matches = list(
        Match.objects.filter(
            stage__league__tournament=tournament,
            scheduled_start__isnull=False,
            scheduled_start__gte=low - datetime.timedelta(days=1),
            scheduled_start__lt=high,
            is_bye=False,
        )
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "home_team",
            "away_team",
        )
        .order_by("scheduled_start", "pk")
    )
    return _blocked(tournament, matches, only=set(block_ids))


def _blocked(tournament, matches, only=None) -> list[Problem]:
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    blocks = EventBlock.objects.filter(
        tournament=tournament, kind__in=[EventBlock.Kind.BLOCKED, EventBlock.Kind.SOFT]
    )
    if only is not None:
        blocks = blocks.filter(pk__in=only)
    blocks = list(blocks)
    found = []
    for match in matches:
        start, end = _span(match)
        for block in blocks:
            if block.league_id not in (None, match.stage.league_id):
                continue
            b_start = datetime.datetime.combine(block.date, block.starts_at, tzinfo=tz)
            b_end = datetime.datetime.combine(block.date, block.ends_at, tzinfo=tz)
            if start < b_end and b_start < end:
                kind = SOFT_BLOCK if block.kind == EventBlock.Kind.SOFT else BLOCKED_PERIOD
                found.append(Problem(kind, match, None, block.name, block_id=block.pk))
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
                            Problem(BEFORE_FEEDERS, match, feeder, "starts before its feeder ends")
                        )
    return found
