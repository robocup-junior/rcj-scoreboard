"""Team events read for display: what teams, staff and the public see (published views)."""

from __future__ import annotations

import copy
from collections.abc import Iterable

from django.db.models import Q, prefetch_related_objects

from core import audience as audience_module
from core import audience_readers
from core.models import Field
from core.team_events.models import TeamEvent
from core.team_events.service import _team_rows, audiences, scope_team_ids

#: Events for everyone: an audience that ticks Everyone, or none (an event written with scope
#: fields only) and no scope. An event for referees only has empty scope fields too, so the
#: audience tells the two apart.
_EVERYONE_Q = Q(disciplines="", leagues__isnull=True, teams__isnull=True) & (
    Q(audience={}) | Q(audience__everyone=True)
)


def scope_q(*, team=None, league=None, discipline=None) -> Q:
    """Events whose scope includes the given team, league or discipline: the whole competition,
    its discipline, its league, and (for a team) the team itself. A league also matches events
    for single teams of that league."""
    q = _EVERYONE_Q
    if team is not None:
        league = team.league
        q |= Q(teams=team)
    if league is not None:
        q |= Q(leagues=league.pk)
        discipline = discipline or league.league_type
        if team is None:
            q |= Q(teams__league_id=league.pk)
    if discipline:
        q |= Q(disciplines__contains=discipline)
    return q


def seen_audiences(events: Iterable[TeamEvent]) -> dict[int, set[int]]:
    """``audiences`` as of the published snapshot: a team added since the last Publish is not in
    it yet and one removed still is (it is told "no longer" at Publish). Events without a
    snapshot read their working scope."""
    events = list(events)
    live = audiences([e for e in events if e.published_snapshot is None])
    rows = None
    found = dict(live)
    for event in events:
        snap = event.published_snapshot
        if snap is None:
            continue
        scope = snap.get("scope") or {}
        if rows is None:
            rows = _team_rows({e.tournament_id for e in events})
        found[event.pk] = scope_team_ids(
            rows,
            disciplines=scope.get("disciplines", ()),
            league_ids=set(scope.get("leagues", ())),
            team_ids=set(scope.get("teams", ())),
            tournament_id=event.tournament_id,
        )
    return found


def published_view(events) -> list[TeamEvent]:
    """Copies of ``events`` as teams and the public see them: the published snapshot laid over
    the working values and audience. Events without a snapshot are
    returned as they are. A view refuses to be saved."""
    from django.utils.dateparse import parse_datetime

    events = list(events)
    todo = [e for e in events if e.published_snapshot is not None]
    # The live seats laid over each view (``audience.with_seats``): read once for all.
    prefetch_related_objects(todo, "teameventuser_set", "teameventreferee_set")
    table_ids = {t for e in todo for t in e.published_snapshot.get("tables", ())}
    tables = Field.objects.in_bulk(table_ids) if table_ids else {}
    links = {
        "teams": ("scope", "teams"),
        "leagues": ("scope", "leagues"),
        "staff_referees": ("people", "referees"),
        "staff_users": ("people", "users"),
    }
    related = {}
    for name, (section, key) in links.items():
        ids = {pk for e in todo for pk in (e.published_snapshot.get(section) or {}).get(key, ())}
        if ids:
            model = getattr(todo[0], name).model
            rows = model.objects.filter(pk__in=ids)
            if name == "teams":
                rows = rows.select_related("league")
            related[name] = {row.pk: row for row in rows}
        else:
            related[name] = {}
    directories = {}
    out = []
    for event in events:
        snap = event.published_snapshot
        if snap is None:
            out.append(event)
            continue
        view = copy.copy(event)
        view.name = snap.get("name", event.name)
        view.kind = snap.get("kind", event.kind)
        view.categories = list(snap.get("categories", event.categories))
        view.starts_at = parse_datetime(snap["start"]) if snap.get("start") else event.starts_at
        view.ends_at = parse_datetime(snap["end"]) if snap.get("end") else event.ends_at
        view.status = snap.get("status", event.status)
        view.public = bool(snap.get("public", event.public))
        if snap.get("audience"):
            view.audience = audience_readers.with_seats(event, snap["audience"])
        else:
            if event.tournament_id not in directories:
                directories[event.tournament_id] = audience_module.Directory(event.tournament)
            view.audience = audience_readers.seen(event, directories[event.tournament_id])
        view.disciplines = ",".join(
            (snap.get("scope") or {}).get("disciplines", event.discipline_list)
        )
        view._prefetched_objects_cache = dict(getattr(event, "_prefetched_objects_cache", {}))
        for name, (section, key) in links.items():
            if section not in snap:
                continue
            ids = (snap[section] or {}).get(key, ())
            rows = getattr(event, name).model.objects.filter(pk__in=ids)
            # A normal related queryset preserves .values_list() as well as the prefetched
            # .all() path, without fetching these same snapshot links once per event.
            rows._result_cache = [related[name][pk] for pk in ids if pk in related[name]]
            view._prefetched_objects_cache[name] = rows
        view._seen_fields = [tables[t] for t in snap.get("tables", ()) if t in tables]
        view._published_view = True
        out.append(view)
    return out


def events_for_team(team, *, public: bool, include_venue: bool = False):
    """The events a team may see: public ones for the public page, else every published one.

    An event is for a team when its scope includes it (the whole competition, the team's
    discipline or league, or the team itself). Internal events never. Cancelled events are
    returned (the team is told) unless ``public``. The venue-level kinds (lunch, blocked
    period, soft block, note) are left out unless ``include_venue``.
    """
    tournament = team.league.tournament
    rows = TeamEvent.objects.filter(
        tournament=tournament,
        published_at__isnull=False,
    ).prefetch_related("fields", "leagues", "teams__league", "staff_referees", "staff_users")
    directory = audience_module.Directory(tournament)
    found = published_view(rows.order_by("starts_at", "pk"))
    return [
        event
        for event in found
        if team.pk
        in audience_module.resolve(tournament, audience_readers.effective(event), directory).teams
        and (include_venue or not event.is_venue)
        and (not public or (event.public and not event.is_cancelled))
    ]


def calendar_events(tournament, *, league=None, team=None, discipline=None, start=None, end=None):
    """The events that belong on a calendar filtered to a league, a team or a discipline.

    No filter: every event. A league filter keeps the events for the whole competition, for
    the league's discipline, for the league and for single teams of it; a team filter
    keeps the team's own events plus every event of a higher scope it belongs to (its
    league, its discipline, the whole competition). ``start``/``end`` (aware datetimes) clip
    to events that overlap the window. Visibility is not applied here: the caller does.
    """
    rows = TeamEvent.objects.filter(tournament=tournament)
    if team is not None:
        rows = rows.filter(scope_q(team=team))
    elif league is not None:
        rows = rows.filter(scope_q(league=league))
    elif discipline:
        rows = rows.filter(
            _EVERYONE_Q
            | Q(disciplines__contains=discipline)
            | Q(leagues__league_type=discipline)
            | Q(teams__league__league_type=discipline)
        )
    if start is not None:
        rows = rows.filter(ends_at__gt=start)
    if end is not None:
        rows = rows.filter(starts_at__lt=end)
    return (
        rows.prefetch_related("leagues", "teams__league", "fields", "staff_referees", "staff_users")
        .distinct()
        .order_by("starts_at", "pk")
    )


def events_for_staff(tournament, *, referee_ids=(), user=None, include_draft: bool):
    """Events whose audience reaches a linked referee or account, for their own schedule: the
    referees sections, Everyone, a named person, or the account they sign in with.

    ``include_draft`` is for the person's own page; a page others can open leaves drafts out.
    """
    wanted = set(referee_ids)
    user_id = user.pk if user is not None and user.is_authenticated else None
    rows = TeamEvent.objects.filter(tournament=tournament)
    if not include_draft:
        rows = rows.filter(published_at__isnull=False)
    rows = rows.prefetch_related("fields", "leagues", "teams", "staff_referees", "staff_users")
    rows = rows.order_by()
    if not wanted and user_id is None:
        return []
    directory = audience_module.Directory(tournament)
    rows = list(rows) if include_draft else published_view(rows)
    mine = [
        event
        for event in rows
        if not event.is_venue
        and (
            wanted & audience_readers.referee_ids(event, directory)
            or (user_id is not None and user_id in audience_readers.user_ids(event, directory))
        )
    ]
    # Published snapshots can replace the start times stored in the database.
    return sorted(mine, key=lambda event: (event.starts_at, event.pk))


def public_events(tournament):
    """Published, public and not cancelled: what the public schedule's "Other events" lists."""
    rows = (
        TeamEvent.objects.filter(tournament=tournament, published_at__isnull=False)
        .prefetch_related("leagues", "teams", "fields")
        .order_by("starts_at", "pk")
    )
    return [e for e in published_view(rows) if e.public and not e.is_cancelled and not e.is_venue]
