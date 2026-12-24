"""Team events as export items (#411, U011).

A team's feed carries the events it is invited to (its own, its league's) that are visible to
teams or public; a referee's feed carries the events they staff. Draft events, cancelled
events and other teams' events stay out, and only the name, kind and place are exported: never
the staff label. Each event has a stable id (``teamevent-<pk>``) and its real end time.
"""

from __future__ import annotations

from django.utils.translation import gettext

from core.ical.export import ExportItem, ExportRequest
from core.models import TeamEvent
from core.notifications.wording import KINDS
from core.team_events.display import events_for_staff, events_for_team


def _item(event: TeamEvent, *categories: str) -> ExportItem:
    kind = event.get_kind_display()
    return ExportItem(
        key=f"teamevent-{event.pk}",
        summary=event.name,
        starts_at=event.starts_at,
        ends_at=event.ends_at,
        location=event.place_label,
        categories=(gettext(kind) if kind in KINDS else kind, *categories),
    )


def export_items(request: ExportRequest) -> list[ExportItem]:
    if request.scope == "team" and request.team is not None:
        team = request.team
        events = events_for_team(team, public=False)
        return [_item(e, team.league.abbrev) for e in events if not e.is_cancelled]
    if request.scope == "referee" and request.referee is not None:
        referee = request.referee
        events = events_for_staff(
            request.tournament,
            referee_ids=[referee.pk],
            user=referee.person.user,
            include_draft=False,
        )
        return [_item(e, gettext("Referee")) for e in events if not e.is_cancelled]
    return []
