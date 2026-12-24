"""Venue-level events as export items (#411): blocked periods, lunch windows, soft blocks and
notes. They are calendar events of the venue kinds (``core.team_events.models.VENUE_KINDS``);
the other events of a team's feed come from ``core.ical.team_events``."""

from __future__ import annotations

from django.utils.translation import gettext, gettext_noop

from core.ical.export import ExportItem, ExportRequest
from core.models import TeamEvent
from core.team_events.display import published_view
from core.team_events.models import VENUE_KINDS
from core.team_events.service import scope_league_ids

#: The kinds without what the form adds in brackets.
_KINDS = {
    TeamEvent.Kind.BLOCKED: gettext_noop("Avoid"),
    TeamEvent.Kind.LUNCH: gettext_noop("Lunch"),
    TeamEvent.Kind.SOFT: gettext_noop("Try to avoid"),
    TeamEvent.Kind.INFO: gettext_noop("Note"),
}


def team_visible(event: TeamEvent) -> bool:
    """May a team's feed show this venue event? Lunch and blocked periods (they explain the gaps
    in a team's day) unless they are drafts, which are staff only as the form promises; notes only
    when they are public (decision, 2026-10-29). Soft blocks are a planning aid and stay out."""
    if event.kind in (TeamEvent.Kind.LUNCH, TeamEvent.Kind.BLOCKED):
        return event.is_published
    return event.kind == TeamEvent.Kind.INFO and event.is_published and event.public


def _key(event: TeamEvent) -> str:
    # Events migrated from the old event blocks keep the id their subscribers already know.
    old = (event.external_ref or {}).get("event_block_id")
    return f"block-{old}" if old else f"teamevent-{event.pk}"


def export_items(request: ExportRequest) -> list[ExportItem]:
    """Event and league feeds list every venue event of the event (a staff view of the venue). A team
    feed lists the lunch and blocked periods that apply to its league, since they explain the
    gaps in its day (``team_visible``); the referee feed lists none."""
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
        found = []
        for event in events:
            ids = scope_league_ids(event, leagues)
            if (ids is None or league_id in ids) and (
                request.scope == "league" or team_visible(event)
            ):
                found.append(event)
        events = found
    items = []
    for event in events:
        kind = _KINDS[event.kind]
        item = ExportItem(
            key=_key(event),
            summary=event.name,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            categories=(gettext(kind),),
        )
        items.append(item)
    return items
