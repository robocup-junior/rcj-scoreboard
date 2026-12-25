"""Team timelines contain places and times, never maps, contacts or portal tokens."""

from dataclasses import dataclass
from datetime import datetime

from django.utils import timezone

from core.calendar import feed as calendar_feed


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
    # For the calendar export: when it ends and a stable id; the pages ignore both.
    ends: datetime | None = None
    key: str = ""
    # "match", "run" or "event": the template shows a badge for the last.
    kind: str = "match"


def team_schedule(team, *, public=False):
    """The team's matches, runs and calendar items as published, in ``upcoming``, ``unscheduled``
    and ``past``. ``public``: what the public sees of it, over once its time has passed and
    without the cancelled ones."""
    now = timezone.now()
    rows = [
        TeamAppointment(
            when=entry.start,
            title=entry.title_for(team),
            venue=entry.location or "Field to be confirmed",
            stage=entry.stage.name,
            round=entry.round,
            finished=(entry.start is not None and entry.start < now) if public else entry.done,
            ends=entry.end,
            key=entry.key,
        )
        for entry in calendar_feed.published(team=team)
        if not (public and entry.cancelled)
    ]
    rows += _event_rows(team, public=public)
    rows += calendar_feed.from_hook("planned", team, public)
    upcoming = sorted((r for r in rows if not r.finished and r.when), key=lambda r: r.when)
    unscheduled = [r for r in rows if not r.finished and r.when is None]
    past = sorted(
        (r for r in rows if r.finished), key=lambda r: (r.when is not None, r.when), reverse=True
    )
    return {"upcoming": upcoming, "unscheduled": unscheduled, "past": past}


def _event_rows(team, *, public):
    """Interviews, presentations and the like. Never the staff line or the linked staff."""
    from core.team_events.categories import attach_labels
    from core.team_events.display import events_for_team

    now = timezone.now()
    rows = []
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
