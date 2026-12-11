"""Rest problems predicted for matches without a time yet, for the to-do list (REQ-SSC-027).

Auto-place leaves a match unplaced when it only fits dangerously close to a team's other
match (``TEAM_REST``); the rest-clash page (``rest_resolution``) runs auto-place as a dry run
to find those. That is too slow for every load of the league page or the Dashboard, so this
reads only the stored match times: a match of a Swiss or knockout stage that must come after
matches with a time (its feeders, its teams' earlier matches, earlier rounds, the seed stage)
and end before matches with a time that depend on it, with room between them for the match
but not for the rest on both sides. Tables, hours and events are not looked at, so it finds
fewer problems than auto-place would; the to-do links to the rest-clash page for the rest.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from typing import NamedTuple

from soccer.models import Match, ScheduleTemplate
from soccer.schedule.dependencies import (
    _RESULT_ORDERED_STAGE_TYPES,
    _dependency_ceiling,
    _dependency_floor,
    _team_ends,
    _waits_for,
)
from soccer.schedule.timing import effective_match_duration, rest_gap


class _StoredMatches(NamedTuple):
    """What :func:`_dependency_ceiling` reads from a scheduling state, from stored rows only."""

    fixed_matches: list[Match]
    dependency_matches: list[Match]


class RestPrediction(NamedTuple):
    match: Match
    #: The matches it must come after end here.
    after: datetime.datetime
    #: It must end by then: the matches after it start (less untimed knockout matches between).
    before: datetime.datetime


def predicted_rest_problems(tournament, stages) -> list[RestPrediction]:
    """The matches of ``stages`` without a time that only fit by breaking a team's rest.

    One query for the tournament's matches; nothing is placed or written.
    """
    ordered = [stage for stage in stages if stage.stage_type in _RESULT_ORDERED_STAGE_TYPES]
    if not ordered:
        return []
    rest = (
        ScheduleTemplate.objects.filter(tournament=tournament)
        .values_list("rest_threshold_minutes", flat=True)
        .first()
    )
    if not rest:
        return []
    matches = list(
        Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "stage__soccer_config",
            "stage_round",
        )
        .order_by("sequence", "id")
    )
    timed: dict[int, list[Match]] = defaultdict(list)
    untimed: dict[int, list[Match]] = defaultdict(list)
    for match in matches:
        if match.scheduled_start is not None:
            timed[match.stage_id].append(match)
        elif match.status == Match.Status.SCHEDULED:
            untimed[match.stage_id].append(match)
    stored = _StoredMatches([m for group in timed.values() for m in group], matches)
    out = []
    for stage in ordered:
        pending = untimed.get(stage.pk, [])
        if not pending:
            continue
        config = getattr(stage, "soccer_config", None)
        source_id = config.seed_source_stage_id if config is not None else None
        source = None if source_id is None else timed.get(source_id, [])
        ends = _team_ends(timed.get(stage.pk, []), source)
        source_untimed = [] if source_id is None else untimed.get(source_id, [])
        for match in pending:
            others = [m for m in pending if m.pk != match.pk]
            # Auto-place places what it waits for first; that match is predicted on its own.
            if _waits_for(match, others, source_untimed) is not None:
                continue
            prediction = _predict(match, ends, stored)
            if prediction is not None:
                out.append(prediction)
    return out


def _predict(match, ends, stored) -> RestPrediction | None:
    after = _dependency_floor(match, ends)
    before = _dependency_ceiling(match, stored)
    if after is None or before is None:
        return None
    duration = effective_match_duration(match)
    if after + duration > before:
        return None  # no room even without rest: an order problem, not a rest one
    gap = rest_gap(match.stage.league)
    rested_before = _dependency_ceiling(match, stored, rest=True)
    if after + gap + duration <= rested_before - gap:
        return None
    return RestPrediction(match, after, before)
