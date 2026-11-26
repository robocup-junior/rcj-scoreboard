"""The league's overall round schedule (D-W-20): each round's time span, derived from its matches.

Shown on the referee's own schedule page beside "what do I referee". Nothing is stored. Rounds are
the progress board's groups (Swiss round, group, knockout round). A viewer without schedule
rights reads the published version (the snapshot); the staff pages read the working values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from soccer.models import Match
from soccer.publish.snapshot import published_view
from soccer.schedule.autoplace import effective_match_duration
from soccer.stages.sections import sections


@dataclass
class RoundSpan:
    stage_name: str
    title: str
    match_count: int
    start: datetime | None
    end: datetime | None
    #: Matches of the round without a time yet.
    unscheduled: int


@dataclass
class LeagueRounds:
    league: object
    rounds: list[RoundSpan]


def _span(stage, title, matches) -> RoundSpan:
    starts = [m.scheduled_start for m in matches if m.scheduled_start]
    ends = [m.scheduled_start + effective_match_duration(m) for m in matches if m.scheduled_start]
    end = max([*ends, *starts]) if starts else None
    return RoundSpan(
        stage_name=stage.name,
        title=title,
        match_count=len(matches),
        start=min(starts) if starts else None,
        end=end,
        unscheduled=sum(1 for m in matches if not m.scheduled_start),
    )


def league_round_schedules(leagues, *, working: bool = False) -> list[LeagueRounds]:
    """For each of ``leagues`` its rounds with their time spans, in play order. ``working``
    reads the working values and every match; otherwise only published matches, as published."""
    leagues = list(leagues)
    out = []
    for league in leagues:
        rows = []
        for stage in league.stages.filter(league_app="soccer").order_by("order"):
            qs = Match.objects.filter(stage=stage, is_bye=False).select_related("stage_round")
            if not working:
                qs = qs.published()
            matches = list(qs.order_by("sequence", "id"))
            if not working:
                matches = published_view(matches)
            matches = [m for m in matches if m.status != Match.Status.CANCELLED]
            rows.extend(_span(stage, title, ms) for title, ms in sections(stage, matches) if ms)
        if rows:
            out.append(LeagueRounds(league, rows))
    return out
