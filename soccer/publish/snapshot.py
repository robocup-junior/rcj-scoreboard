"""What a published match looked like when it was published (2026-11-04).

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

States (``publish_state``): ``internal`` (never published, or unpublished), ``published`` (the
snapshot equals the working values) and ``changed`` (they differ); their words are a calendar
item's (``core.publish.state.label``). A published match without a snapshot (set by hand outside
the services) reads its working values, so it counts as ``published``.

Readers call :func:`published_view`: it returns copies of the matches with the snapshot laid over
the working values, so the readers' own code (labels, durations, venues) keeps working. A view
refuses to be saved.
"""

from __future__ import annotations

import copy
import datetime as dt

from django.utils.dateparse import parse_datetime

from core.models import Field, Team
from core.visibility import Visibility

INTERNAL = "internal"
PUBLISHED = "published"
CHANGED = "changed"

#: Snapshot key -> what it holds, for the "what changed" text of the staff pages.
FIELD_LABELS = {
    "start": "start time",
    "duration": "duration",
    "field": "field",
    "home_team": "home team",
    "away_team": "away team",
    "home_placeholder": "home placeholder",
    "away_placeholder": "away placeholder",
    "hide_placeholders": "placeholder display",
    "referees": "referees",
    "cancelled": "cancelled",
}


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


def referees_of(match) -> list[list]:
    """The match's referee assignments as ``[referee id, role]`` pairs, sorted. Uses a
    ``match_referees`` prefetch when there is one."""
    if match.pk is None:
        return []
    return sorted([mr.referee_id, mr.role] for mr in match.match_referees.all())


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


def snapshot_of(match) -> dict:
    """The working values the public and teams would see if the match were published now."""
    from soccer.schedule.timing import effective_match_duration

    values = {name: getattr(match, name) for name in SNAPSHOT_COLUMNS}
    return snapshot_from(
        {
            **values,
            "effective_duration": effective_match_duration(match),
            "referees": referees_of(match),
        }
    )


def same_snapshot(published: dict, current: dict) -> bool:
    """Equal snapshots. A published one without the referees (written before they were part of
    it, or by a ``values()`` row that has none) is not compared on them. Older snapshots
    without an effective duration retain their legacy comparison behavior."""
    for optional in ("referees", "effective_duration"):
        if optional not in published or optional not in current:
            published = {k: v for k, v in published.items() if k != optional}
            current = {k: v for k, v in current.items() if k != optional}
    return published == current


def row_has_changes(values) -> bool:
    """For a ``values()`` row that also has ``visibility`` and ``published_snapshot``."""
    snap = values["published_snapshot"]
    return (
        values["visibility"] == Visibility.PUBLISHED
        and snap is not None
        and not same_snapshot(snap, snapshot_from(values))
    )


def publish_state(match) -> str:
    if match.visibility != Visibility.PUBLISHED:
        return INTERNAL
    snap = match.published_snapshot
    if snap is None or same_snapshot(snap, snapshot_of(match)):
        return PUBLISHED
    return CHANGED


def changed_fields(old: dict | None, new: dict | None) -> list[str]:
    """Snapshot keys that differ (everything, when one side is missing)."""
    if old is None or new is None:
        return list(FIELD_LABELS)
    changed = [
        key
        for key in FIELD_LABELS
        if (key != "referees" or ("referees" in old and "referees" in new))
        and old.get(key) != new.get(key)
    ]
    if (
        "effective_duration" in old
        and "effective_duration" in new
        and old["effective_duration"] != new["effective_duration"]
        and "duration" not in changed
    ):
        changed.append("duration")
    return changed


def differences(match) -> list[str]:
    """Readable names of the working values that differ from the published snapshot."""
    if publish_state(match) != CHANGED:
        return []
    return [
        FIELD_LABELS[key] for key in changed_fields(match.published_snapshot, snapshot_of(match))
    ]


def only_what_the_caller_may_see(queryset, staff, leagues):
    """Drop internal matches of the leagues where the caller cannot edit the schedule.

    Decision Q6 (2026-11-05): internal (unpublished) matches are visible only to people who
    can edit a league's schedule (hosts included); someone who may only view the schedule sees
    the published matches. ``leagues`` are the leagues the page covers. Nothing about a hidden
    match reaches the page, so no counts or conflicts leak either.
    """
    from core.roles import Cap

    hidden = [lg.pk for lg in leagues if Cap.SCHEDULE_EDIT not in staff.caps(lg)]
    if not hidden:
        return queryset
    return queryset.exclude(visibility=Visibility.INTERNAL, stage__league_id__in=hidden)


def swapped(match, home_id, away_id) -> bool:
    """Whether the published teams are not the ones that play. A published placeholder ("Winner
    of SF1") resolved to the team that played is no swap."""
    return any(
        shown is not None and shown != played
        for shown, played in ((home_id, match.home_team_id), (away_id, match.away_team_id))
    )


def another_team_played(match) -> bool:
    """A published match whose score belongs to teams the public does not see in it."""
    snap = match.published_snapshot
    return snap is not None and swapped(match, snap.get("home_team"), snap.get("away_team"))


def public_teams(match) -> tuple:
    """The ids of the teams the public sees in ``match``, home first. A published placeholder
    whose team is known by now counts as that team."""
    snap = match.published_snapshot or {}
    return (
        snap.get("home_team") or match.home_team_id,
        snap.get("away_team") or match.away_team_id,
    )


def turned(one, other) -> bool:
    """Whether two pairs of teams (home, away) share a team that is on the other side."""
    return any(a is not None and a == b for a, b in zip(one, reversed(other), strict=True))


def cancelled_in_public(match) -> bool:
    """Whether the public sees the match as cancelled: a change waits for Publish."""
    snap = match.published_snapshot
    if snap is None:
        return match.status == match.Status.CANCELLED
    return bool(snap.get("cancelled"))


def field_in_public(match) -> int | None:
    """The pk of the field the public sees the match on: a change waits for Publish."""
    snap = match.published_snapshot
    return match.field_id if snap is None else snap.get("field")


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
        if view.status in match.REPORTED_STATUSES and swapped(
            match, view.home_team_id, view.away_team_id
        ):
            view.status = match.Status.SCHEDULED
            for name in match._RESULT_FIELDS:
                setattr(view, name, None)
        view._published_view = True
        out.append(view)
    return out
