"""What a calendar feed lists, as export items: the one entry point is :func:`collect_items`.

Core adds the venue events (lunch, blocks, notes), a team's schedule and the calendar items of a
team's or a referee's feed. Matches and runs come from the calendar's providers
(``core.calendar.feed``), so this module names no sport.
"""

from __future__ import annotations

from core.audience import load_columns
from core.calendar import feed as calendar_feed
from core.ical.export import ExportItem, ExportRequest
from core.models import TeamEvent
from core.team_events.display import events_for_staff, events_for_team, published_view
from core.team_events.models import VENUE_KINDS
from core.team_events.service import scope_league_ids
from core.teams.schedule import team_schedule

_NO_PLACE = {"Field to be confirmed", "To be decided"}


def collect_items(request: ExportRequest) -> list[ExportItem]:
    return [
        *_venue_events(request),
        *_team_schedule(request),
        *_calendar_items(request),
        *_matches_and_runs(request),
    ]


# --- matches and runs ------------------------------------------------------------------------


def _matches_and_runs(request: ExportRequest) -> list[ExportItem]:
    """An event or a league feed lists what has a time and is not cancelled, as the public sees it;
    a referee's feed what they referee or judge. A team's come with its schedule."""
    if request.scope == "referee":
        return calendar_feed.from_hook("seats", request.referee)
    if request.scope == "team":
        return []
    return [
        ExportItem.of(entry, entry.summary, entry.kind.title())
        for entry in calendar_feed.published(leagues=request.leagues)
        if entry.start is not None and not entry.cancelled
    ]


# --- venue events ----------------------------------------------------------------------------


def _venue_events(request: ExportRequest) -> list[ExportItem]:
    """Event and league feeds list every venue event (a staff view of the venue). A team feed
    lists the ones that apply to its league and explain the gaps in its day
    (:func:`_team_visible`); the referee feed lists none."""
    if request.scope == "referee":
        return []
    rows = TeamEvent.objects.filter(tournament=request.tournament)
    if request.scope == "team":
        rows = published_view(rows.filter(published_at__isnull=False))
    events = [e for e in rows if e.kind in VENUE_KINDS and not e.is_cancelled]
    if request.scope == "team":
        events = [e for e in events if _team_visible(e)]
    if request.scope != "event":
        league_id = request.team.league_id if request.scope == "team" else request.leagues[0].pk
        leagues = list(request.tournament.leagues.all())
        load_columns(events)
        scopes = [(e, scope_league_ids(e, leagues)) for e in events]
        events = [e for e, ids in scopes if ids is None or league_id in ids]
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


def _team_visible(event: TeamEvent) -> bool:
    """May a team's feed show this venue event? Published lunch and blocked periods (they explain
    the gaps in a team's day), and published notes when they are public. Soft blocks are a
    planning aid and stay out."""
    if event.kind in (TeamEvent.Kind.LUNCH, TeamEvent.Kind.BLOCKED):
        return event.is_published
    return event.kind == TeamEvent.Kind.INFO and event.is_published and event.public


def _venue_key(event: TeamEvent) -> str:
    # Events migrated from the old event blocks keep the id their subscribers already know.
    old = (event.external_ref or {}).get("event_block_id")
    return f"block-{old}" if old else f"teamevent-{event.pk}"


# --- a team's schedule -----------------------------------------------------------------------


def _team_schedule(request: ExportRequest) -> list[ExportItem]:
    """What the team's public schedule page shows (``team_schedule(public=True)``), so the
    exclusions are the page's: no drafts, cancelled rows, results, referees, contacts, notes or
    staff text. A pending Swiss round reads "opponent and field to be decided" and spans the
    round's window."""
    if request.scope != "team":
        return []
    schedule = team_schedule(request.team, public=True)
    items = []
    for row in schedule["upcoming"] + schedule["past"]:
        # Calendar items come from ``_calendar_items``: a team's own feed shows the
        # teams-visible ones too, which the public schedule page leaves out.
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
                categories=(request.team.league.abbrev,),
            )
        )
    return items


# --- calendar items --------------------------------------------------------------------------


def _calendar_items(request: ExportRequest) -> list[ExportItem]:
    """A team's feed carries the events it is invited to (its own, its league's) that are visible
    to teams or public; a referee's feed the events they staff. Draft and cancelled events stay
    out, and only the name, kind and place are exported: never the staff label."""
    if request.scope == "team":
        events = events_for_team(request.team, public=False)
        category = request.team.league.abbrev
    elif request.scope == "referee":
        events = events_for_staff(
            request.tournament,
            referee_ids=[request.referee.pk],
            user=request.referee.person.user,
            include_draft=False,
        )
        category = "Referee"
    else:
        return []
    return [
        ExportItem(
            key=f"teamevent-{event.pk}",
            summary=event.name,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            location=event.place_label,
            categories=(event.get_kind_display(), category),
        )
        for event in events
        if not event.is_cancelled
    ]
