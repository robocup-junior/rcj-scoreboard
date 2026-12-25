"""What a published match looked like when it was published.

A match has *working* values (the columns staff edit) and, once published, a *published
snapshot*: the fields teams and the public see. Staff can rearrange a published match and save
it without telling anyone; teams, the public pages, the calendar feeds and the notifications
read the snapshot until the host publishes the changes (``soccer.publish.matches``).

In the snapshot: start, the duration override and effective duration, field, both teams or
placeholders, ``hide_placeholders``, whether the match is cancelled and the referee assignments
(``[referee id, role]`` pairs; the referees' own notices, V8-10, and the full schedule read
them). Not in it: results and status (standings and results stay public and live). A result
shows only while each published team played it: after an unpublished team change the match
shows as published and still to play, so a score never stands next to a team that did not play
it. A published placeholder that a feeder result filled in keeps the score.

``Match.publish_snapshot`` takes one, and ``core.publish.state`` compares it with the published
one, as for a calendar item.

Readers call :func:`published_view`: it returns copies of the matches with the snapshot laid over
the working values, so the readers' own code (labels, durations, venues) keeps working. A view
refuses to be saved.
"""

from __future__ import annotations

import copy
import datetime as dt

from django.utils.dateparse import parse_datetime

from core.models import Field, Team
from core.publish import state as publish_state
from core.visibility import Visibility

#: The Match columns the snapshot is made of, as ``Match.objects.values()`` names them.
SNAPSHOT_COLUMNS = (
    "scheduled_start",
    "duration",
    "field_id",
    "home_team_id",
    "away_team_id",
    "home_placeholder",
    "away_placeholder",
    "hide_placeholders",
    "status",
)


def snapshot_from(values) -> dict:
    """The snapshot of a mapping with the ``SNAPSHOT_COLUMNS`` (a ``values()`` row) and,
    optionally, ``referees`` (a list of ``[referee id, role]``)."""
    start, duration = values["scheduled_start"], values["duration"]
    snap = {
        "start": start.astimezone(dt.UTC).isoformat() if start else None,
        "duration": duration.total_seconds() if duration is not None else None,
        "field": values["field_id"],
        "home_team": values["home_team_id"],
        "away_team": values["away_team_id"],
        "home_placeholder": values["home_placeholder"],
        "away_placeholder": values["away_placeholder"],
        "hide_placeholders": bool(values["hide_placeholders"]),
        "cancelled": values["status"] == "cancelled",
    }
    if values.get("effective_duration") is not None:
        snap["effective_duration"] = values["effective_duration"].total_seconds()
    if values.get("referees") is not None:
        snap["referees"] = [list(pair) for pair in values["referees"]]
    return snap


def row_has_changes(values) -> bool:
    """For a ``values()`` row that also has ``visibility`` and ``published_snapshot``."""
    snap = values["published_snapshot"]
    return (
        values["visibility"] == Visibility.PUBLISHED
        and snap is not None
        and not publish_state.same(snap, snapshot_from(values))
    )


def only_what_the_caller_may_see(queryset, staff, leagues):
    """Drop internal matches of the leagues where the caller cannot edit the schedule.

    Internal (unpublished) matches are visible only to people who can edit a league's schedule
    (hosts included); someone who may only view the schedule sees the published matches.
    ``leagues`` are the leagues the page covers. Nothing about a hidden match reaches the page,
    so no counts or conflicts leak either.
    """
    from core.roles import Cap

    hidden = [lg.pk for lg in leagues if Cap.SCHEDULE_EDIT not in staff.caps(lg)]
    if not hidden:
        return queryset
    return queryset.exclude(visibility=Visibility.INTERNAL, stage__league_id__in=hidden)


def published_view(matches) -> list:
    """Copies of ``matches`` as teams and the public see them.

    Matches without a snapshot are returned as they are. Missing fields or teams read as empty.
    """
    matches = list(matches)
    todo = [m for m in matches if m.published_snapshot is not None]
    if not todo:
        return matches
    snaps = {m.pk: m.published_snapshot for m in todo}
    team_ids = {
        snaps[m.pk][side]
        for m in todo
        for side in ("home_team", "away_team")
        if snaps[m.pk].get(side) is not None
    }
    field_ids = {snaps[m.pk]["field"] for m in todo if snaps[m.pk].get("field") is not None}
    teams = Team.objects.in_bulk(team_ids)
    fields = Field.objects.in_bulk(field_ids)
    out = []
    for match in matches:
        snap = snaps.get(match.pk) if match.published_snapshot is not None else None
        if snap is None:
            out.append(match)
            continue
        view = copy.copy(match)
        view.scheduled_start = parse_datetime(snap["start"]) if snap.get("start") else None
        duration = snap.get("effective_duration", snap.get("duration"))
        view.duration = dt.timedelta(seconds=duration) if duration is not None else None
        view.field = fields.get(snap.get("field"))
        if snap.get("cancelled"):
            view.status = match.Status.CANCELLED
        elif match.status == match.Status.CANCELLED:
            view.status = match.Status.SCHEDULED
        view.home_team = teams.get(snap.get("home_team"))
        view.away_team = teams.get(snap.get("away_team"))
        view.home_placeholder = snap.get("home_placeholder", "")
        view.away_placeholder = snap.get("away_placeholder", "")
        view.hide_placeholders = bool(snap.get("hide_placeholders"))
        # A published placeholder ("Winner of SF1") resolved to the team that played is no swap.
        published = (view.home_team_id, view.away_team_id)
        played_by = (match.home_team_id, match.away_team_id)
        if view.status in match.REPORTED_STATUSES and any(
            shown is not None and shown != played
            for shown, played in zip(published, played_by, strict=True)
        ):
            view.status = match.Status.SCHEDULED
            for name in match._RESULT_FIELDS:
                setattr(view, name, None)
        view._published_view = True
        out.append(view)
    return out
