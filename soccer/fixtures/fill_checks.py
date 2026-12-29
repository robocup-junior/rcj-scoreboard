"""What filling a planned row does to the teams it now holds (V1-16).

A row planned ahead keeps its time and table where the assignment is still valid. The teams
paired into it later may already play at that time (red: a team in two places at once), have
less than the rest threshold around it, or hear about it very late (amber). The checks are
the ones a hand placement gets, with the same kinds and the same confirmations.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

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
    #: The registry key of its sentence, and what fills it in.
    sentence: str
    values: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        """In the reader's language: the audit log asks for it again in English."""
        return registry.sentence(self.sentence, **self.values)

    @property
    def line(self) -> str:
        return f"{self.code}: {self.text}"


def fill_problems(stage, proposal, now=None) -> list[FillProblem]:
    """The problems of the teams the proposal puts into planned rows that already have a time."""
    from soccer.schedule.timing import effective_match_duration, rest_gap, short_notice_gap

    fills = {m.fills: m for m in proposal.matches if m.fills is not None and not m.is_bye}
    if not fills:
        return []
    rows = list(
        Match.objects.filter(pk__in=fills, scheduled_start__isnull=False).select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
    )
    teams = {
        row.pk: [
            (side, team)
            for side, seat in (("home", fills[row.pk].home_seat), ("away", fills[row.pk].away_seat))
            if (team := proposal.team_at(seat)) is not None
        ]
        for row in rows
    }
    team_ids = {team.pk for sides in teams.values() for _side, team in sides}
    others = list(
        Match.objects.filter(
            Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids),
            scheduled_start__isnull=False,
            is_bye=False,
        )
        .exclude(pk__in=[row.pk for row in rows])
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
    )
    now = now or timezone.now()
    found = []
    for row in sorted(rows, key=lambda r: r.pk):
        gap = rest_gap(row.stage.league)
        start = row.scheduled_start
        end = start + effective_match_duration(row)
        overlap_sides, rest_who = [], []
        for side, team in teams[row.pk]:
            for other in others:
                if team.pk not in (other.home_team_id, other.away_team_id):
                    continue
                o_start = other.scheduled_start
                o_end = o_start + effective_match_duration(other)
                if start < o_end and o_start < end:
                    overlap_sides.append(side)
                    break
            else:
                for other in others:
                    if team.pk not in (other.home_team_id, other.away_team_id):
                        continue
                    o_start = other.scheduled_start
                    o_end = o_start + effective_match_duration(other)
                    if gap and (o_end <= start < o_end + gap or end <= o_start < end + gap):
                        rest_who.append(side)
                        break
        for side in overlap_sides:
            found.append(
                FillProblem(registry.TEAM_OVERLAP, row.code, registry.TEAM_OVERLAP, {"side": side})
            )
        if rest_who:
            who = " and ".join(f"{side}" for side in rest_who) + (
                " teams" if len(rest_who) > 1 else " team"
            )
            minutes = row.stage.league.tournament.schedule_template.rest_threshold_minutes
            found.append(
                FillProblem(
                    registry.TEAM_REST,
                    row.code,
                    registry.TEAM_REST,
                    {"who": who, "minutes": minutes},
                )
            )
        notice = short_notice_gap(row.stage.league)
        if start < now:
            # Instead of "starts less than N minutes from now" (Q53 b): confirmed the same way.
            found.append(FillProblem(registry.SHORT_NOTICE, row.code, registry.PAST_START))
        elif notice > datetime.timedelta(0) and start < now + notice:
            minutes = row.stage.league.tournament.schedule_template.short_notice_minutes
            found.append(
                FillProblem(
                    registry.SHORT_NOTICE, row.code, registry.SHORT_NOTICE, {"minutes": minutes}
                )
            )
    return found
