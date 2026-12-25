"""What filling a planned row does to the teams it now holds.

A row planned ahead keeps its time and table where the assignment is still valid. The teams
paired into it later may already play at that time (red: a team in two places at once), have
less than the rest threshold around it, or hear about it very late (amber). The checks are
the ones a hand placement gets, with the same kinds and the same confirmations.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Q
from django.utils import timezone

from soccer.models import Match
from soccer.schedule import warnings as registry


class FillNeedsConfirmation(Exception):
    """A fill has problems the host has not confirmed; nothing was written."""

    def __init__(self, problems):
        self.problems = problems
        self.kinds = sorted({p.kind for p in problems})
        self.level = registry.level_of(self.kinds)
        super().__init__("; ".join(p.line for p in problems))


@dataclass(frozen=True)
class FillProblem:
    kind: str
    code: str
    text: str

    @property
    def line(self) -> str:
        return f"{self.code}: {self.text}"


def fill_problems(proposal) -> list[FillProblem]:
    """The problems of the teams the proposal puts into planned rows that already have a time."""
    from soccer.schedule.occupancy import team_clash
    from soccer.schedule.timing import match_span, rest_gap, short_notice_gap

    fills = {m.fills: m for m in proposal.matches if m.fills is not None and not m.is_bye}
    if not fills:
        return []
    rows = list(
        Match.objects.filter(pk__in=fills, scheduled_start__isnull=False)
        .with_timing()
        .order_by("pk")
    )
    teams = {
        row.pk: [
            (side, team.pk)
            for side, seat in (("home", fills[row.pk].home_seat), ("away", fills[row.pk].away_seat))
            if (team := proposal.team_at(seat)) is not None
        ]
        for row in rows
    }
    team_ids = {team_id for sides in teams.values() for _side, team_id in sides}
    busy: dict[int, list] = {team_id: [] for team_id in team_ids}
    for other in (
        Match.objects.filter(
            Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids),
            scheduled_start__isnull=False,
            is_bye=False,
        )
        .holding_a_slot()
        .exclude(pk__in=[row.pk for row in rows])
        .with_timing()
    ):
        for team_id in {other.home_team_id, other.away_team_id} & team_ids:
            busy[team_id].append(match_span(other))
    now = timezone.now()
    found = []

    def add(kind, row, text):
        found.append(FillProblem(kind, row.code, text))

    for row in rows:
        league = row.stage.league
        template = league.tournament.schedule_template
        span, gap = match_span(row), rest_gap(league)
        clashes = {
            side: {team_clash(span, other, gap) for other in busy[team_id]}
            for side, team_id in teams[row.pk]
        }
        short = []
        for side, kinds in clashes.items():
            if registry.TEAM_OVERLAP in kinds:
                add(registry.TEAM_OVERLAP, row, registry.sentence(registry.TEAM_OVERLAP, side=side))
            elif registry.TEAM_REST in kinds:
                short.append(side)
        if short:
            who = " and ".join(short) + (" teams" if len(short) > 1 else " team")
            minutes = template.rest_threshold_minutes
            add(
                registry.TEAM_REST,
                row,
                registry.sentence(registry.TEAM_REST, who=who, minutes=minutes),
            )
        start = row.scheduled_start
        if start < now:
            # Instead of "starts less than N minutes from now", and confirmed the same way.
            add(registry.SHORT_NOTICE, row, registry.sentence(registry.PAST_START))
        elif start < now + short_notice_gap(league):
            minutes = template.short_notice_minutes
            add(
                registry.SHORT_NOTICE,
                row,
                registry.sentence(registry.SHORT_NOTICE, minutes=minutes),
            )
    return found
