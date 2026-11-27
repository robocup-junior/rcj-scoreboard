"""Team timelines contain places and times, never maps, contacts or portal tokens."""

import zoneinfo
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Q
from django.utils import timezone

from core.models import Stage, StageEntry, StageRound
from core.visibility import Visibility
from rescue.models import RescueRun
from soccer.models import Match
from soccer.published import published_view
from soccer.scoring import match_counted_goals


def team_matches(team, *related) -> list:
    """The team's published matches as published: teams, the public page, the calendar feed and
    the team calendar see published matches only (2026-11-03); internal ones are for staff.
    They read the published snapshot, not the working values (2026-11-04): staff may be
    rearranging. The JSON lookups pre-select the matches whose snapshot names the team."""
    candidates = (
        Match.objects.published()
        .filter(
            Q(published_snapshot__home_team=team.pk)
            | Q(published_snapshot__away_team=team.pk)
            | Q(published_snapshot__isnull=True, home_team=team)
            | Q(published_snapshot__isnull=True, away_team=team),
            stage__league=team.league,
            is_bye=False,
        )
        .select_related(*related)
    )
    return [m for m in published_view(candidates) if team.pk in (m.home_team_id, m.away_team_id)]


def published_runs(rows):
    """The runs teams and the public may see: Rescue keeps ``Stage.status`` for now (V6, decided
    2026-11-03), so its runs are still gated by the stage's draft status. Soccer no longer reads
    it. The team calendar, the team's Coming up and the public pages all read this."""
    return rows.exclude(stage__status=Stage.Status.DRAFT)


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
    # For the calendar export (#411): when it ends and a stable id; the pages ignore both.
    ends: datetime | None = None
    key: str = ""
    # "match", "run" or "event": the template shows a badge for the last.
    kind: str = "match"


def team_schedule(team, *, include_results=False, public=False):
    rows = []
    # No stage status is read for Soccer any more.
    matches = [
        m
        for m in team_matches(team, "stage__league", "field", "home_team", "away_team")
        if not (public and m.status == Match.Status.CANCELLED)
    ]
    for match in matches:
        # An empty slot reads "Winner SF1", or "Opponent to be decided" when the match hides
        # its placeholders; a known opponent always shows.
        opponent_side = "away" if match.home_team_id == team.pk else "home"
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
                title=f"Soccer vs {match.side_label_for_teams(opponent_side)}",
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
                ends=_match_end(match),
                key=f"match-{match.pk}",
            )
        )
    rows.extend(_event_rows(team, public=public))
    rows.extend(_planned_rounds(team, public=public, include_results=include_results))
    # Teams and the public alike never see the runs of a draft stage (one rule, one place).
    runs = published_runs(
        RescueRun.objects.filter(team=team, stage__league=team.league)
    ).select_related("field", "round", "map", "stage")
    if public:
        runs = runs.exclude(status=RescueRun.Status.CANCELLED)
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
                ends=_run_end(run),
                key=f"run-{run.pk}",
            )
        )
    upcoming = sorted((r for r in rows if not r.finished and r.when), key=lambda r: r.when)
    unscheduled = [r for r in rows if not r.finished and r.when is None]
    past = sorted(
        (r for r in rows if r.finished), key=lambda r: (r.when is not None, r.when), reverse=True
    )
    return {"upcoming": upcoming, "unscheduled": unscheduled, "past": past}


def _match_end(match):
    if match.scheduled_start is None:
        return None
    from django.core.exceptions import ObjectDoesNotExist

    from soccer.scheduling import effective_match_duration

    try:
        return match.scheduled_start + effective_match_duration(match)
    except ObjectDoesNotExist:
        return None


def _run_end(run):
    if run.start_time is None:
        return None
    return run.start_time + run.length


def _event_rows(team, *, public):
    """Interviews, presentations and the like. Never the staff line or the linked staff."""
    from core.team_events import events_for_team

    now = timezone.now()
    rows = []
    from core.event_categories import attach_labels

    for event in attach_labels(team.league.tournament, events_for_team(team, public=public)):
        cancelled = event.is_cancelled
        rows.append(
            TeamAppointment(
                when=event.starts_at,
                title=event.name,
                venue=event.place_label or "Location to be confirmed",
                stage=event.get_kind_display(),
                round="",
                status="Cancelled" if cancelled else "",
                finished=cancelled or event.ends_at < now,
                kind="event",
            )
        )
    return rows


def _planned_rounds(team, *, public, include_results):
    """Swiss rounds planned ahead that the team will play in: a window, not an opponent.

    "Round 3 · between 10:00 and 11:30, opponent and field to be decided". Without times
    the round is listed as not yet scheduled.
    """
    from soccer.scheduling import effective_match_duration

    rounds = StageRound.objects.filter(
        stage__league=team.league,
        paired_at__isnull=True,
        stage__entries__team=team,
        stage__entries__status=StageEntry.Status.ACTIVE,
    ).select_related("stage")
    # A planned round shows once it has published matches; an internal round shows nothing.
    rounds = rounds.filter(matches__visibility=Visibility.PUBLISHED, matches__is_bye=False)
    appointments = []
    for round_ in rounds.distinct():
        matches = [
            m
            for m in published_view(
                Match.objects.published()
                .filter(stage_round=round_, is_bye=False)
                .select_related("stage__league__tournament__schedule_template")
            )
            if m.status != Match.Status.CANCELLED and m.scheduled_start is not None
        ]
        label = f"Round {round_.index}"
        title = f"Soccer {label.lower()}: opponent and field to be decided"
        if not matches:
            appointments.append(
                TeamAppointment(
                    when=None,
                    title=title,
                    venue="To be decided",
                    stage=round_.stage.name,
                    round=f"{label} (not yet scheduled)",
                    status="Pairing pending" if include_results else "",
                    finished=False,
                )
            )
            continue
        tz = zoneinfo.ZoneInfo(round_.stage.league.tournament.timezone)
        first = min(m.scheduled_start for m in matches)
        last = max(m.scheduled_start + effective_match_duration(m) for m in matches)
        appointments.append(
            TeamAppointment(
                when=first,
                title=title,
                venue="To be decided",
                stage=round_.stage.name,
                round=(
                    f"{label} · between {first.astimezone(tz):%H:%M} and {last.astimezone(tz):%H:%M}"
                ),
                status="Pairing pending" if include_results else "",
                finished=public and last < timezone.now(),
                ends=last,
                key=f"round-{round_.pk}",
            )
        )
    return appointments
