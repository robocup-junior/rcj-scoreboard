"""Calendar drag and drop for events: the amber marks and the move.

An event warns for the matches of the teams in its scope that overlap it (and a table it holds
is busy). Dragging one shows where that would happen: the same overlap check the event form
runs (``core.team_events.overlaps.overlap_warnings``), asked for every candidate start at once. Nothing is
refused; the move goes through ``save_team_event`` (archive lock, validation, audit) and asks
for a confirmation when there are overlaps.
"""

from __future__ import annotations

import datetime
import zoneinfo

from core.team_events.models import TeamEvent
from core.team_events.overlaps import overlap_warnings, summarise
from core.team_events.service import Probe
from core.team_events.writes import _probe, save_team_event


def event_data(event: TeamEvent, *, starts_at, ends_at) -> dict:
    """The service data of ``event`` with a new time (everything else as it is)."""
    custom = event.custom_start
    if custom is not None:
        custom = custom + (starts_at - event.starts_at)
    return {
        "name": event.name,
        "kind": event.kind,
        "starts_at": starts_at,
        "ends_at": ends_at,
        "fields": list(event.fields.all()),
        "staff": event.staff,
        "public": event.public,
        "status": event.status,
        "scheduling": event.scheduling,
        "grid_after": event.grid_after,
        "custom_start": custom,
        "disciplines": event.discipline_list,
        "leagues": list(event.leagues.all()),
        "teams": list(event.teams.all()),
        "staff_referees": list(event.staff_referees.all()),
        "staff_users": list(event.staff_users.all()),
        **({"audience": event.audience} if event.audience else {}),
    }


def event_marks(event: TeamEvent, days, *, minutes_from, minutes_to, step=5) -> dict:
    """Candidate starts (every ``step`` minutes, per day) where the event would overlap
    something it warns about: ``{"marks": [{"day", "start", "reasons"}]}``."""
    tournament = event.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    duration = event.ends_at - event.starts_at
    data = event_data(event, starts_at=event.starts_at, ends_at=event.ends_at)
    base = _probe(tournament, data, key=None, exclude_pk=event.pk)
    if not base.team_ids and not base.field_ids:
        return {"marks": []}
    probes, starts = [], {}
    for day in days:
        midnight = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
        for minute in range(
            minutes_from,
            max(minutes_from, minutes_to - int(duration.total_seconds() // 60)) + 1,
            step,
        ):
            start = midnight + datetime.timedelta(minutes=minute)
            key = (day.isoformat(), minute)
            starts[key] = start
            probes.append(
                Probe(
                    key=key,
                    starts_at=start,
                    ends_at=start + duration,
                    team_ids=base.team_ids,
                    field_ids=base.field_ids,
                    exclude_pk=event.pk,
                    staff_referee_ids=base.staff_referee_ids,
                    staff_user_ids=base.staff_user_ids,
                )
            )
    found = overlap_warnings(tournament, probes)
    marks = []
    for (day, minute), warnings in found.items():
        if warnings:
            marks.append({"day": day, "start": minute, "reasons": summarise(warnings, 3)})
    return {"marks": marks}


def move_event(
    tournament, event: TeamEvent, *, starts_at, confirm: bool, swap_field=None
) -> TeamEvent:
    """Move ``event`` to start at ``starts_at``, keeping its length; ``swap_field`` ``(from,
    to)`` also moves it from one of its locations to another. Raises what ``save_team_event``
    raises (overlaps on the new location warn like any other)."""
    duration = event.ends_at - event.starts_at
    data = event_data(event, starts_at=starts_at, ends_at=starts_at + duration)
    if swap_field is not None:
        source, target = swap_field
        data["fields"] = [f for f in data["fields"] if f.pk != source.pk] + [target]
    return save_team_event(tournament, data, event=event, confirm=confirm)
