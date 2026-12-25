"""The export providers (#411): who contributes entries to a feed.

Core owns venue-level events (blocks, lunch, notes), a team's schedule, and calendar items of a
team's or referee's feed. Sport-specific matches and runs come from the calendar's providers
(``core.calendar.feed``): each with an ``ical(request)`` hook adds its rows.
"""

from __future__ import annotations

from django.utils.module_loading import import_string

from core.calendar import feed as calendar_feed
from core.ical.export import ExportItem, ExportRequest
from core.models import TeamEvent
from core.team_events.categories import attach_labels
from core.team_events.display import events_for_staff, events_for_team, published_view
from core.team_events.models import VENUE_KINDS
from core.team_events.service import scope_league_ids
from core.teams.schedule import team_schedule

_NO_PLACE = {"Field to be confirmed", "To be decided"}


def team_visible(event: TeamEvent) -> bool:
    """May a team's feed show this venue event?"""
    if event.kind in (TeamEvent.Kind.LUNCH, TeamEvent.Kind.BLOCKED):
        return event.is_published
    return event.kind == TeamEvent.Kind.INFO and event.is_published and event.public


def _venue_key(event: TeamEvent) -> str:
    old = (event.external_ref or {}).get("event_block_id")
    return f"block-{old}" if old else f"teamevent-{event.pk}"


def export_block_items(request: ExportRequest) -> list[ExportItem]:
    """Venue-level events: blocked periods, lunch windows, soft blocks and notes."""
    if request.scope not in ("event", "league", "team"):
        return []
    tournament = request.tournament
    leagues = list(tournament.leagues.all())
    rows = TeamEvent.objects.filter(tournament=tournament).prefetch_related("leagues")
    events = (
        published_view(rows.filter(published_at__isnull=False)) if request.scope == "team" else rows
    )
    events = [e for e in events if e.kind in VENUE_KINDS and not e.is_cancelled]
    if request.scope in ("league", "team"):
        league_id = (
            request.leagues[0].pk
            if request.scope == "league"
            else (request.team.league_id if request.team else None)
        )
        events = [
            event
            for event in events
            if ((ids := scope_league_ids(event, leagues)) is None or league_id in ids)
            and (request.scope == "league" or team_visible(event))
        ]
    attach_labels(tournament, events)
    return [
        ExportItem(
            key=_venue_key(event),
            summary=event.name,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            categories=(event.get_kind_display().split(" (")[0],),
        )
        for event in events
    ]


def export_team_schedule_items(request: ExportRequest) -> list[ExportItem]:
    """A team's calendar: what its public schedule page shows, minus team events."""
    if request.scope != "team" or request.team is None:
        return []
    team = request.team
    schedule = team_schedule(team, public=True)
    items = []
    for row in schedule["upcoming"] + schedule["past"]:
        if row.kind == "event" or row.when is None or not row.key:
            continue
        ends = row.ends or row.when
        if ends <= row.when:
            continue
        items.append(
            ExportItem(
                key=f"{row.key}",
                summary=row.title,
                starts_at=row.when,
                ends_at=ends,
                location="" if row.venue in _NO_PLACE else row.venue,
                categories=(team.league.abbrev,),
                finished=row.finished,
            )
        )
    return items


def _team_event_item(event: TeamEvent, *categories: str) -> ExportItem:
    return ExportItem(
        key=f"teamevent-{event.pk}",
        summary=event.name,
        starts_at=event.starts_at,
        ends_at=event.ends_at,
        location=event.place_label,
        categories=(event.get_kind_display(), *categories),
    )


def export_team_event_items(request: ExportRequest) -> list[ExportItem]:
    """Team events a team is invited to, or a referee or an account staffs."""
    if request.scope == "team" and request.team is not None:
        team = request.team
        events = [e for e in events_for_team(team, public=False) if not e.is_cancelled]
        attach_labels(request.tournament, events)
        return [_team_event_item(e, team.league.abbrev) for e in events]
    if request.scope == "referee" and request.referee is not None:
        referee = request.referee
        events = [
            e
            for e in events_for_staff(
                request.tournament,
                referee_ids=[referee.pk],
                user=referee.person.user,
                include_draft=False,
            )
            if not e.is_cancelled
        ]
        attach_labels(request.tournament, events)
        return [_team_event_item(e, "Referee") for e in events]
    if request.scope == "user" and request.user is not None:
        events = [
            e
            for e in events_for_staff(
                request.tournament, referee_ids=[], user=request.user, include_draft=False
            )
            if not e.is_cancelled
        ]
        attach_labels(request.tournament, events)
        return [_team_event_item(e, "Staff") for e in events]
    return []


CORE_PROVIDERS = (
    export_block_items,
    export_team_schedule_items,
    export_team_event_items,
)


def collect_items(request: ExportRequest, paths=None) -> list[ExportItem]:
    items: list[ExportItem] = []
    providers = CORE_PROVIDERS if paths is None else [import_string(p) for p in paths]
    for fn in providers:
        items.extend(fn(request))
    for provider in calendar_feed.providers():
        if hasattr(provider, "ical"):
            items.extend(provider.ical(request))
    return items
