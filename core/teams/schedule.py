"""Team timelines contain places and times, never maps, contacts or portal tokens."""

import zoneinfo
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext

from core.models import Stage, StageEntry, StageRound
from core.visibility import Visibility
from rescue.models import RescueRun
from rescue.rules.service import time_limits
from soccer.models import Match
from soccer.publish.snapshot import published_view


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
    finished: bool
    # Only a calendar item says something here ("Cancelled").
    status: str = ""
    # For the calendar export (#411): when it ends and a stable id; the pages ignore both.
    ends: datetime | None = None
    key: str = ""
    # False while ``venue`` only says that there is none yet.
    placed: bool = True
    # "match", "run" or "event": the template shows a badge for the last.
    kind: str = "match"


def team_schedule(team, *, public=False):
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
        rows.append(
            TeamAppointment(
                when=match.scheduled_start,
                title=gettext("Soccer vs %(opponent)s")
                % {"opponent": match.side_label_for_teams(opponent_side)},
                venue=match.field.name if match.field else gettext("Field to be confirmed"),
                stage=match.stage.name,
                round=gettext("Match %(number)s") % {"number": match.sequence},
                finished=(
                    match.scheduled_start is not None and match.scheduled_start < timezone.now()
                )
                if public
                else match.status in Match.TERMINAL_STATUSES,
                ends=_match_end(match),
                key=f"match-{match.pk}",
                placed=match.field is not None,
            )
        )
    rows.extend(_event_rows(team, public=public))
    rows.extend(_planned_rounds(team, public=public))
    # Teams and the public alike never see the runs of a draft stage (one rule, one place).
    runs = list(
        published_runs(
            RescueRun.objects.filter(team=team, stage__league=team.league)
        ).select_related("field", "round", "map", "stage")
    )
    limits = time_limits({run.stage_id for run in runs})
    for run in runs:
        finished = run.status in RescueRun.FINISHED_STATUSES
        if public:
            finished = run.start_time is not None and run.start_time < timezone.now()
        rows.append(
            TeamAppointment(
                when=run.start_time,
                title=gettext("Rescue run %(number)s") % {"number": run.reference},
                venue=run.field.name,
                stage=run.stage.name,
                round=run.round.name if run.round else "",
                finished=finished,
                ends=run.start_time and run.start_time + run.length_with(limits[run.stage_id]),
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

    from soccer.schedule.timing import effective_match_duration

    try:
        return match.scheduled_start + effective_match_duration(match)
    except ObjectDoesNotExist:
        return None


def _event_rows(team, *, public):
    """Interviews, presentations and the like. Never the staff line or the linked staff."""
    from core.team_events.display import events_for_team

    now = timezone.now()
    rows = []
    from core.team_events.categories import attach_labels, shown_label

    for event in attach_labels(team.league.tournament, events_for_team(team, public=public)):
        cancelled = event.is_cancelled
        rows.append(
            TeamAppointment(
                when=event.starts_at,
                title=event.name,
                venue=event.place_label or gettext("Location to be confirmed"),
                stage=str(shown_label(event)),
                round="",
                status=gettext("Cancelled") if cancelled else "",
                finished=cancelled or event.ends_at < now,
                kind="event",
            )
        )
    return rows


def _planned_rounds(team, *, public):
    """Swiss rounds planned ahead that the team will play in: a window, not an opponent.

    "Round 3 · between 10:00 and 11:30, opponent and field to be decided". Without times
    the round is listed as not yet scheduled.
    """
    from soccer.schedule.timing import effective_match_duration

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
        published = published_view(
            Match.objects.published()
            .filter(stage_round=round_, is_bye=False)
            .select_related("stage__league__tournament__schedule_template")
        )
        if any(
            team.pk in (m.home_team_id, m.away_team_id)
            for m in published
            if m.status != Match.Status.CANCELLED
        ):
            continue  # set by hand into a match of this round: the team sees that match
        matches = [
            m
            for m in published
            if m.status != Match.Status.CANCELLED and m.scheduled_start is not None
        ]
        title = gettext("Soccer round %(number)s: opponent and field to be decided") % {
            "number": round_.index
        }
        if not matches:
            appointments.append(
                TeamAppointment(
                    when=None,
                    title=title,
                    venue=gettext("To be decided"),
                    stage=round_.stage.name,
                    round=gettext("Round %(number)s (not yet scheduled)")
                    % {"number": round_.index},
                    finished=False,
                    placed=False,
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
                venue=gettext("To be decided"),
                stage=round_.stage.name,
                round=gettext("Round %(number)s · between %(start)s and %(end)s")
                % {
                    "number": round_.index,
                    "start": f"{first.astimezone(tz):%H:%M}",
                    "end": f"{last.astimezone(tz):%H:%M %Z}",
                },
                finished=public and last < timezone.now(),
                ends=last,
                key=f"round-{round_.pk}",
                placed=False,
            )
        )
    return appointments
