"""Team events as notification items (#435 E5).

One provider for ``core.notifications.items``; the planner, outbox, batching, opt-in, log and
"Why wasn't I notified?" are #184's. A team event is announced as a schedule item of every
team in its audience (its own teams and the teams of its leagues, as of now):

* ``draft`` events produce nothing; ``teams`` events go to the teams' opted-in contacts;
  ``public`` events also to people who follow a team.
* a time or place change, a cancellation, a team added or removed and a newly published event
  all reach people as #184's "new / changed / no longer" lines, batched and revert-suppressed
  by the planner, so a first publish of 150 interview slots is one message per contact.
* the reminder lead is the event's own ``reminder_lead_minutes`` when set, else the
  tournament's; the wording reads "Interview in 15 minutes, Room B".
* never in an item: the staff note, linked staff, other teams.
"""

from __future__ import annotations

from django.utils import timezone

from core.notifications.audience import audience
from core.notifications.items import Item, provider
from core.team_event_models import TeamEvent
from core.team_events import audiences


@provider
def team_event_items(tournament) -> list[Item]:
    events = list(
        TeamEvent.objects.filter(
            tournament=tournament,
            visibility__in=[TeamEvent.Visibility.TEAMS, TeamEvent.Visibility.PUBLIC],
        )
        .select_related("field")
        .prefetch_related("teams", "leagues")
    )
    if not events:
        return []
    members = audiences(events)
    now = timezone.now()
    items = []
    for event in events:
        fp = {
            "start": event.starts_at.isoformat(),
            "field": event.place_label,
            "name": event.name,
            "status": event.status,
        }
        for team_id in sorted(members[event.pk]):
            items.append(
                Item(
                    key=f"event:{event.pk}",
                    scope=("team", team_id),
                    title=event.name,
                    start=event.starts_at,
                    fp=fp,
                    finished=event.ends_at < now,
                    cancelled=event.is_cancelled,
                    extra={"kind_label": event.get_kind_display()},
                    lead_minutes=event.reminder_lead_minutes,
                    public=event.visibility == TeamEvent.Visibility.PUBLIC,
                )
            )
    return items


def affected_recipients(tournament, events, target: str) -> dict | None:
    """What publishing ``events`` to ``target`` (``teams`` or ``public``) will tell people.

    ``None`` when notifications are not switched on for the tournament: nobody is told.
    """
    from core.models import NotificationSettings

    conf = NotificationSettings.objects.filter(tournament=tournament, enabled=True).first()
    if conf is None:
        return None
    events = list(events)
    team_ids = set().union(*audiences(events).values()) if events else set()
    addresses = set()
    for email, aud in audience(tournament).items():
        if aud.team_ids & team_ids or (
            target == TeamEvent.Visibility.PUBLIC and aud.follow_team_ids & team_ids
        ):
            addresses.add(email)
    return {
        "addresses": len(addresses),
        "teams": len(team_ids),
        "events": len(events),
        "batch_minutes": conf.batch_minutes,
        "reminders": conf.reminders_enabled,
    }
