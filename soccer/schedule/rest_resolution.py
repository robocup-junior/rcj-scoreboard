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

from django.utils.translation import get_language, pgettext
from django.utils.translation import gettext as _

from core.i18n.catalogs import ENGLISH
from core.models import Team
from soccer.models import Match
from soccer.results import standings
from soccer.schedule.autoplace import _earliest_slot, _pick_referees, predict_autoplace
from soccer.schedule.dependencies import _dependency_ceiling
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.report import UnplacedReason
from soccer.schedule.timing import effective_match_duration, referees_per_match_for, rest_gap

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
    # Places between the team and the qualification line; ``None`` without a cut.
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
    return sum(1 for (_start, end), (start, _end) in pairwise(ordered) if start - end < gap)


def _gaps(intervals, start, end):
    """The free time before and after ``[start, end)`` to the team's neighbouring matches."""
    before = [start - e for s, e in intervals if e <= start]
    after = [s - end for s, e in intervals if s >= end]
    return min(before, default=None), min(after, default=None)


def _distance(rank, num_qualifiers):
    if num_qualifiers is None:
        return None
    return num_qualifiers - rank + 1 if rank <= num_qualifiers else rank - num_qualifiers


def _standing_lookup(stage):
    rows = standings.compute(stage)
    num_q = standings._num_qualifiers(stage)
    return {row.team.pk: (row.rank, len(rows), _distance(row.rank, num_q)) for row in rows}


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
    """``3rd``, in the page's language (``3.`` in German)."""
    if get_language() != ENGLISH:
        return pgettext("place in a ranking", "%(place)s.") % {"place": n}
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _reasons(hits, template) -> list[str]:
    reasons = []
    for hit in hits:
        minutes = int(hit.gap.total_seconds() // 60)
        parts = [
            _("%(team)s: %(minutes)s min of rest") % {"team": hit.team.name, "minutes": minutes}
        ]
        if template.rest_spread_evenly:
            parts.append(_("%(count)s back-to-back so far") % {"count": hit.back_to_back})
        if template.rest_prefer_low_stakes and hit.rank is not None:
            parts.append(
                _("ranked %(place)s of %(total)s") % {"place": _ordinal(hit.rank), "total": hit.of}
            )
            if hit.distance is not None:
                parts.append(_("%(distance)s from the cut") % {"distance": hit.distance})
        reasons.append(", ".join(parts))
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
    for _attempt in range(MAX_OPTIONS):
        slot = _earliest_slot(match, state, not_before=cursor, rest=False)
        if slot is None:
            break
        start, pitch = slot
        hits = _hits(match, start, state, standing)
        reasons = _reasons(hits, template)
        if not_before is not None and start < not_before + rest_gap(match.stage.league):
            # Winner placeholders have no team occupancy yet, but still need feeder rest.
            minutes = int((start - not_before).total_seconds() // 60)
            reasons.append(
                _("%(minutes)s min of rest after the preceding matches") % {"minutes": minutes}
            )
        if ceiling is not None:
            available = ceiling - start - effective_match_duration(match)
            required = rest_gap(match.stage.league) + ceiling - rested_ceiling
            if available < required:
                minutes = int(available.total_seconds() // 60)
                if required == rest_gap(match.stage.league):
                    reasons.append(
                        _("%(minutes)s min of rest before the following matches")
                        % {"minutes": minutes}
                    )
                else:
                    needed = int(required.total_seconds() // 60)
                    reasons.append(
                        _(
                            "%(minutes)s min available for %(needed)s min of rest before the "
                            "following matches"
                        )
                        % {"minutes": minutes, "needed": needed}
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
