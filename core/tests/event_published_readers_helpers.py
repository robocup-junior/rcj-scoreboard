"""Helpers shared between tests, moved out of ``test_event_published_readers``."""

from core import audience_readers
from core.team_events.writes import save_team_event


def change(event, **values):
    data = {
        "name": event.name,
        "kind": event.kind,
        "categories": event.categories,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "fields": list(event.fields.all()),
        "public": event.public,
        "status": event.status,
        "audience": audience_readers.effective(event),
    }
    save_team_event(event.tournament, {**data, **values}, event=event, confirm=True)
    event.refresh_from_db()
    return event
