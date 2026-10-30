"""Team timelines contain places and times, never maps, contacts or portal tokens."""

from dataclasses import dataclass
from datetime import datetime

from django.db.models import Q
from django.utils import timezone

from core.models import Stage
from rescue.models import RescueRun
from soccer.models import Match
from soccer.scoring import match_counted_goals


@dataclass(frozen=True)
class TeamAppointment:
    when: datetime | None
    title: str
    venue: str
    stage: str
    round: str
    status: str
    finished: bool
    result: str = ""


def team_schedule(team, *, include_results=False, public=False):
    rows = []
    matches = Match.objects.filter(
        Q(home_team=team) | Q(away_team=team), stage__league=team.league, is_bye=False
    ).select_related("stage__league", "field", "home_team", "away_team")
    if public:
        matches = matches.exclude(stage__status=Stage.Status.DRAFT).exclude(
            status=Match.Status.CANCELLED
        )
    for match in matches:
        opponent = match.away_team if match.home_team_id == team.pk else match.home_team
        placeholder = (
            match.away_placeholder if match.home_team_id == team.pk else match.home_placeholder
        )
        result = ""
        if (
            include_results
            and match.status in Match.REPORTED_STATUSES
            and match.home_goals is not None
        ):
            own_goals, opponent_goals = (
                (match.home_goals, match.away_goals)
                if match.home_team_id == team.pk
                else (match.away_goals, match.home_goals)
            )
            result = f"{own_goals} : {opponent_goals}"
            counted = match_counted_goals(match, match.stage.league.goal_diff_cap)
            if counted is not None and counted != (match.home_goals, match.away_goals):
                own_c, opp_c = counted if match.home_team_id == team.pk else counted[::-1]
                result += f" (counts as {own_c} : {opp_c})"
        rows.append(
            TeamAppointment(
                when=match.scheduled_start,
                title=f"Soccer vs {opponent.name if opponent else placeholder or 'TBD'}",
                venue=match.field.name if match.field else "Field to be confirmed",
                stage=match.stage.name,
                round=f"Match {match.sequence}",
                status=match.status_label if include_results else "",
                finished=(
                    match.scheduled_start is not None and match.scheduled_start < timezone.now()
                )
                if public
                else match.status in Match.TERMINAL_STATUSES,
                result=result,
            )
        )
    runs = RescueRun.objects.filter(team=team, stage__league=team.league).select_related(
        "field", "round", "stage"
    )
    if public:
        runs = runs.exclude(stage__status=Stage.Status.DRAFT).exclude(
            status=RescueRun.Status.CANCELLED
        )
    for run in runs:
        finished = run.status in (
            RescueRun.Status.SCORED,
            RescueRun.Status.SIGNED,
            RescueRun.Status.CANCELLED,
        )
        if public:
            finished = run.start_time is not None and run.start_time < timezone.now()
        result = str(run.score) if include_results and run.status == RescueRun.Status.SIGNED else ""
        rows.append(
            TeamAppointment(
                when=run.start_time,
                title="Rescue run",
                venue=run.field.name,
                stage=run.stage.name,
                round=run.round.name if run.round else "",
                status=run.get_status_display() if include_results else "",
                finished=finished,
                result=result,
            )
        )
    upcoming = sorted((r for r in rows if not r.finished and r.when), key=lambda r: r.when)
    unscheduled = [r for r in rows if not r.finished and r.when is None]
    past = sorted(
        (r for r in rows if r.finished), key=lambda r: (r.when is not None, r.when), reverse=True
    )
    return {"upcoming": upcoming, "unscheduled": unscheduled, "past": past}
