"""A team's calendar (#411): what its public schedule page shows, as export items.

Built from ``core.teams.schedule.team_schedule(public=True)``, so the exclusions are the page's:
no drafts, cancelled rows, results, referees, contacts, notes or staff text. Team events are
added by ``core.ical.team_events``. A pending Swiss
round reads "opponent and field to be decided" and spans the round's window.
"""

from __future__ import annotations

from core.ical.export import ExportItem, ExportRequest
from core.teams.schedule import team_schedule

_NO_PLACE = {"Field to be confirmed", "To be decided"}


def export_items(request: ExportRequest) -> list[ExportItem]:
    if request.scope != "team" or request.team is None:
        return []
    team = request.team
    schedule = team_schedule(team, public=True)
    items = []
    for row in schedule["upcoming"] + schedule["past"]:
        # Team events come from ``core.ical.team_events``: a team's own feed shows the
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
                categories=(team.league.abbrev,),
            )
        )
    return items
