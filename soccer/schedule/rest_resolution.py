"""Ranked options for a match that only fits by breaking a team's rest (#388 B4b).

Auto-place leaves a match unplaced as ``TEAM_REST`` when the only slots left give one of its
teams less than the league's rest between two matches. This module lists a few such slots,
ranks them by the strategies the host switched on in the schedule settings, and says why each
one is ranked where it is. It only reads; the host confirms one option and the placement goes
through ``change_schedule`` with that match's rest warning accepted.

Ranking, best first: the strategies that are on (``rest_spread_evenly``: teams with the fewest
back-to-back matches so far; ``rest_prefer_low_stakes``: teams furthest from the
qualification line), then the fewest teams hit, then the earliest start. The reasons are the
standings rank and the back-to-back count; no table distance is used.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from itertools import pairwise

from core.models import Team
from soccer.models import Match
from soccer.results import standings
from soccer.schedule.autoplace import _earliest_slot, _pick_referees, predict_autoplace
from soccer.schedule.dependencies import _dependency_ceiling
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.report import UnplacedReason
from soccer.schedule.timing import effective_match_duration, referees_per_match_for, rest_gap
from soccer.stages.intake import cut_receiver, cut_tables

MAX_OPTIONS = 5
_NUDGE = datetime.timedelta(minutes=1)


@dataclass(frozen=True)
class TeamHit:
    """A team of the match that would get less than its rest in this option."""

    team: Team
    gap: datetime.timedelta
    back_to_back: int
    rank: int | None
    of: int | None
    # Places between the team and the qualification line (0: on a place that may qualify);
    # ``None`` without a cut.
    distance: int | None


@dataclass(frozen=True)
class RestOption:
    start: datetime.datetime
    field: object
    hits: list[TeamHit]
    referees: list
    reasons: list[str]
    recommended: bool = False


@dataclass(frozen=True)
class RestClash:
    match: Match
    options: list[RestOption]
    message: str = ""


def _back_to_back(intervals, gap) -> int:
    """How many times the team's own matches already follow each other with less than ``gap``."""
    ordered = sorted(intervals)
    return sum(1 for (_, end), (start, _) in pairwise(ordered) if start - end < gap)


def _gaps(intervals, start, end):
    """The free time before and after ``[start, end)`` to the team's neighbouring matches."""
    before = [start - e for s, e in intervals if e <= start]
    after = [s - end for s, e in intervals if s >= end]
    return min(before, default=None), min(after, default=None)


def _distance(rank, table):
    if rank <= table.sure:
        return table.sure - rank + 1
    return max(rank - table.possible, 0)


def _standing_lookup(stage):
    """``{team id: (rank, of, distance)}`` in the table the team qualifies from: its group's own,
    when the next stage takes the groups one by one."""
    tables = standings.compute_tables(stage)
    receiver = cut_receiver(stage)
    if receiver is None:
        return {row.team.pk: (row.rank, len(tables.overall), None) for row in tables.overall}
    return {
        row.team.pk: (row.rank, len(table.rows), _distance(row.rank, table))
        for table in cut_tables(receiver, tables).values()
        for row in table.rows
    }


def _hits(match, start, state, standing):
    end = start + effective_match_duration(match)
    gap = rest_gap(match.stage.league)
    hits = []
    for team in (match.home_team, match.away_team):
        if team is None:
            continue
        intervals = state.team_occupancy.get(team.pk, [])
        short = [g for g in _gaps(intervals, start, end) if g is not None and g < gap]
        if not short:
            continue
        rank, of, distance = standing.get(team.pk, (None, None, None))
        hits.append(TeamHit(team, min(short), _back_to_back(intervals, gap), rank, of, distance))
    return hits


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _reasons(hits, template) -> list[str]:
    reasons = []
    for hit in hits:
        minutes = int(hit.gap.total_seconds() // 60)
        line = f"{hit.team.name}: {minutes} min of rest"
        if template.rest_spread_evenly:
            line += f", {hit.back_to_back} back-to-back so far"
        if template.rest_prefer_low_stakes and hit.rank is not None:
            line += f", ranked {_ordinal(hit.rank)} of {hit.of}"
            if hit.distance is not None:
                line += f", {hit.distance} from the cut"
        reasons.append(line)
    return reasons


def _sort_key(option, template):
    key = []
    if template.rest_spread_evenly:
        key += [
            max((h.back_to_back for h in option.hits), default=0),
            sum(h.back_to_back for h in option.hits),
        ]
    if template.rest_prefer_low_stakes:
        # The team with the most at stake decides: further from the line is better.
        key.append(-min((h.distance or 0 for h in option.hits), default=0))
    return (*key, len(option.hits), option.start)


def _options_for(match, state, template, standing, n_referees, not_before):
    found = []
    limit = MAX_OPTIONS if template.rest_suggest_candidates else 1
    cursor = not_before
    ceiling = _dependency_ceiling(match, state)
    rested_ceiling = _dependency_ceiling(match, state, rest=True)
    for _ in range(MAX_OPTIONS):
        slot = _earliest_slot(match, state, not_before=cursor, rest=False)
        if slot is None:
            break
        start, pitch = slot
        hits = _hits(match, start, state, standing)
        reasons = _reasons(hits, template)
        if not_before is not None and start < not_before + rest_gap(match.stage.league):
            # Winner placeholders have no team occupancy yet, but still need feeder rest.
            minutes = int((start - not_before).total_seconds() // 60)
            reasons.append(f"{minutes} min of rest after the preceding matches")
        if ceiling is not None:
            available = ceiling - start - effective_match_duration(match)
            required = rest_gap(match.stage.league) + ceiling - rested_ceiling
            if available < required:
                minutes = int(available.total_seconds() // 60)
                if required == rest_gap(match.stage.league):
                    reasons.append(f"{minutes} min of rest before the following matches")
                else:
                    needed = int(required.total_seconds() // 60)
                    reasons.append(
                        f"{minutes} min available for {needed} min of rest before the following matches"
                    )
        if reasons:
            referees = [ref for ref, _role in _pick_referees(match, start, state, n_referees)]
            found.append(RestOption(start, pitch, hits, referees, reasons))
        cursor = start + _NUDGE
        if len(found) >= limit:
            break
    found.sort(key=lambda option: _sort_key(option, template))
    return [
        RestOption(o.start, o.field, o.hits, o.referees, o.reasons, recommended=index == 0)
        for index, o in enumerate(found)
    ]


def rest_clashes(stage) -> list[RestClash]:
    """The stage's matches auto-place would leave as ``TEAM_REST``, each with ranked options."""
    n_referees = referees_per_match_for(stage)[0]
    report = predict_autoplace(stage, n_referees_per_match=n_referees)
    clashes = [u for u in report.unplaced if u.reason is UnplacedReason.TEAM_REST]
    if not clashes:
        return []
    state = _build_preload(stage)
    for placed in report.placed:
        state.add_placement(placed)
    template = stage.league.tournament.schedule_template
    standing = _standing_lookup(stage)
    result = []
    for unplaced in clashes:
        iso = unplaced.detail.get("not_before_iso")
        floor = datetime.datetime.fromisoformat(iso) if iso else None
        options = _options_for(unplaced.match, state, template, standing, n_referees, floor)
        result.append(RestClash(unplaced.match, options, str(unplaced.detail.get("message", ""))))
    return result
