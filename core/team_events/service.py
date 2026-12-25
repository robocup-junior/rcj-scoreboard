"""Team events (#435): who an event is for, who may change it, and busy time.

The shared vocabulary of the other team-event modules lives here too: the warning kinds,
``EventWarning``, ``Probe`` and the two exceptions a write raises (writes are in
``core.team_events.writes``, overlap warnings in ``core.team_events.overlaps``).

Busy time (``event_spans``): a scheduled event blocks its
teams and its table whatever its publish state (hosts plan in draft); a cancelled one never does.
Soccer imports this module, so it imports soccer and rescue only inside functions.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from core.audience import Audience, Directory, people_reached
from core.models import Team
from core.team_events.models import VENUE_KINDS, TeamEvent

Span = tuple[datetime.datetime, datetime.datetime]

TEAM_GAME = "team_game"
TEAM_RUN = "team_run"
TEAM_EVENT = "team_event"
FIELD_GAME = "field_game"
FIELD_EVENT = "field_event"
MANY_TABLES = "many_tables"
STAFF_GAME = "staff_game"
STAFF_REFEREEING = "staff_refereeing"
STAFF_EVENT = "staff_event"
OUTSIDE_DATES = "outside_dates"
TEAM_TRANSITION = "team_transition"
AVOID_BAND = "avoid_band"
TRY_BAND = "try_band"
#: Warnings that are red on the Add events screen (the table or place is taken, or an Avoid
#: period); everything else is amber.
RED_KINDS = frozenset({FIELD_GAME, FIELD_EVENT, AVOID_BAND})


class TeamEventError(Exception):
    """The write is refused; ``errors`` are the messages to show."""

    def __init__(self, errors: Iterable[str]):
        self.errors = list(errors)
        super().__init__(" ".join(self.errors))


@dataclass(frozen=True)
class EventWarning:
    kind: str
    text: str


class TeamEventNeedsConfirmation(Exception):
    def __init__(self, warnings: list[EventWarning]):
        self.warnings = warnings
        super().__init__(f"{len(warnings)} overlap(s) need a confirmation")


@dataclass(frozen=True)
class Probe:
    """One proposed slot to check: when, for whom and on which table."""

    key: object
    starts_at: datetime.datetime
    ends_at: datetime.datetime
    team_ids: frozenset[int]
    field_ids: frozenset[int] = frozenset()
    exclude_pk: int | None = None
    #: The people running the event: linked referees (``Referee`` pks) and accounts (user pks).
    staff_referee_ids: frozenset[int] = frozenset()
    staff_user_ids: frozenset[int] = frozenset()
    #: Clear time a team needs around this slot (its other items may not come closer).
    transition: datetime.timedelta = datetime.timedelta()


# --- Who an event is for ---------------------------------------------------------------


def _team_rows(tournament_ids) -> list[tuple[int, int, str, int]]:
    """``(team id, league id, league type, tournament id)`` of every team of the tournaments."""
    return list(
        Team.objects.filter(league__tournament_id__in=tournament_ids).values_list(
            "pk", "league_id", "league__league_type", "league__tournament_id"
        )
    )


def scope_team_ids(rows, *, disciplines=(), league_ids=(), team_ids=(), tournament_id=None) -> set:
    """The teams a scope covers, from ``_team_rows``. Nothing selected is every team of the
    tournament (the whole competition); otherwise the union of the three parts."""
    disciplines, league_ids, team_ids = set(disciplines), set(league_ids), set(team_ids)
    everyone = not (disciplines or league_ids or team_ids)
    found = set()
    for team_id, league_id, league_type, tid in rows:
        if tournament_id is not None and tid != tournament_id:
            continue
        if everyone or team_id in team_ids or league_id in league_ids or league_type in disciplines:
            found.add(team_id)
    return found


def audiences(events: Iterable[TeamEvent]) -> dict[int, set[int]]:
    """``{event pk: team ids}``: the teams in the event's scope, as of now.

    The teams are those of the event's audience (``core.audience``: Everyone, disciplines, the
    teams sections, their leagues and single teams); an event without an audience reads the
    audience of its scope fields (nothing selected is the whole competition). One query for the teams and the (prefetched)
    link tables, whatever the number of events, so a late-added team is included and a
    ceremony for 150 teams costs the same.
    """
    events = list(events)
    if events:
        from django.db.models import prefetch_related_objects

        prefetch_related_objects(
            events,
            *(
                name
                for name in ("teams", "leagues")
                if not all(name in getattr(e, "_prefetched_objects_cache", {}) for e in events)
            ),
        )
    rows = None
    found = {}
    for event in events:
        if not event.audience:  # written with scope fields only
            own = {team.pk for team in event.teams.all()}
            league_ids = {league.pk for league in event.leagues.all()}
            disciplines = event.discipline_list
            if not (league_ids or disciplines) and own:
                found[event.pk] = own
                continue
            if rows is None:
                rows = _team_rows({e.tournament_id for e in events})
            found[event.pk] = scope_team_ids(
                rows,
                disciplines=disciplines,
                league_ids=league_ids,
                team_ids=own,
                tournament_id=event.tournament_id,
            )
            continue
        a = Audience.from_json(event.audience)
        if not a.everyone and not any(a.groups(("teams",))):
            # explicit teams only (or none): no need to read every team
            found[event.pk] = a.teams
            continue
        if rows is None:
            rows = _team_rows({e.tournament_id for e in events})
        found[event.pk] = a.team_ids(row for row in rows if row[3] == event.tournament_id)
    return found


def event_league_ids(event: TeamEvent, *, leagues=None, team_league_ids=None) -> set[int]:
    """Every league the event touches: the leagues its audience names (its disciplines, teams,
    referee and volunteer sections included) and the leagues of its single teams. Everyone
    touches every league. Callers that have prefetched the tournament's leagues and event teams
    can pass them to avoid a query for each event."""
    if leagues is None:
        leagues = list(event.tournament.leagues.all())
    if not event.audience:  # written with scope fields only
        ids = {league.pk for league in event.leagues.all()}
        if event.is_competition_wide:
            return {lg.pk for lg in leagues}
        ids |= {lg.pk for lg in leagues if lg.league_type in set(event.discipline_list)}
    else:
        ids = Audience.from_json(event.audience).league_ids(leagues)
        if ids is None:
            return {lg.pk for lg in leagues}
    if team_league_ids is None:
        team_league_ids = event.teams.values_list("league_id", flat=True)
    return set(ids) | set(team_league_ids)


def scope_league_ids(event: TeamEvent, leagues) -> frozenset[int] | None:
    """The leagues an item applies to (a venue-level event: blocked period, lunch, soft block,
    note; or any item's band on the calendar): ``None`` for everyone (and for an audience that
    names no league at all, only people), else the set. ``leagues`` are the tournament's."""
    if not event.audience:  # written with scope fields only
        if event.is_competition_wide:
            return None
        wanted = set(event.discipline_list)
        ids = {lg.pk for lg in event.leagues.all()}
        return frozenset(ids | {lg.pk for lg in leagues if lg.league_type in wanted})
    a = Audience.from_json(event.audience)
    ids = a.league_ids(leagues)
    if ids is None:
        return None
    if not ids and not a.teams:
        return None if (a.people or a.sections) else frozenset()
    return frozenset(ids)


def calendar_league_ids(event: TeamEvent, leagues, team_league_ids) -> set[int] | None:
    """The leagues whose calendar draws the item (``core.team_events.feed``): ``None`` for a
    whole-competition item, which every calendar draws, else the leagues of its scope and of its
    single teams (``team_league_ids``). Empty for an audience of people only: no calendar draws
    it. ``leagues`` are the tournament's."""
    if event.is_competition_wide:
        return None
    return set(scope_league_ids(event, leagues) or ()) | set(team_league_ids)


def lunch_events(tournament) -> list[tuple[TeamEvent, int | None]]:
    """``(event, league id or None)`` for every scheduled lunch: one for two leagues is two entries,
    one for the whole competition has league ``None``. An info-only lunch protects nobody's break,
    so it adds no entry."""
    lunches = _per_league(tournament, kind=TeamEvent.Kind.LUNCH)
    return [(event, league_id) for event, league_id in lunches if not event.is_info]


def labelled_events(tournament, scheduling) -> list[tuple[TeamEvent, int | None]]:
    """Like ``lunch_events``, for every scheduled event whose scheduling is ``scheduling``
    (``avoid`` or ``try``), whatever its category. An item scoped to single teams only has no
    league to block, so it adds no entry."""
    return _per_league(tournament, scheduling=scheduling)


def _per_league(tournament, **only) -> list[tuple[TeamEvent, int | None]]:
    rows = (
        TeamEvent.objects.filter(tournament=tournament, status=TeamEvent.Status.SCHEDULED, **only)
        .prefetch_related("leagues")
        .order_by("starts_at", "pk")
    )
    leagues = list(tournament.leagues.all())
    found = []
    for event in rows:
        ids = scope_league_ids(event, leagues)
        found += [(event, league_id) for league_id in ([None] if ids is None else sorted(ids))]
    return found


# --- Who may change an event -----------------------------------------------------------


def is_host(staff) -> bool:
    from core.roles import Cap

    return Cap.TOURNAMENT_SETTINGS in staff.caps()


def editable_leagues(staff, tournament) -> list:
    """The tournament's leagues whose schedule the caller may edit."""
    from core.roles import Cap

    return [
        league
        for league in tournament.leagues.order_by("order", "abbrev")
        if Cap.SCHEDULE_EDIT in staff.caps(league)
    ]


def can_see_drafts(staff, *, editable) -> bool:
    """Draft (staff only) events are for people who can edit a schedule, hosts included.
    Someone who may only view the schedule sees published events."""
    return is_host(staff) or bool(editable)


def can_edit_event(staff, event: TeamEvent, *, editable=None) -> bool:
    """Hosts any event. Anyone else who may edit some league's schedule any event except one
    for the whole competition; an event that touches leagues they cannot schedule
    asks for a confirmation when they save it (``unschedulable_leagues``)."""
    if is_host(staff):
        return True
    if event.is_competition_wide:
        return False
    return bool(editable if editable is not None else editable_leagues(staff, event.tournament))


def unschedulable_leagues(staff, tournament, league_ids: Iterable[int], *, editable) -> list:
    """The leagues among ``league_ids`` the caller may not edit the schedule of (``editable``:
    those they may): what a save must ask the caller to confirm. Hosts have none."""
    if is_host(staff):
        return []
    mine = {lg.pk for lg in editable}
    return [
        lg
        for lg in tournament.leagues.order_by("order", "abbrev")
        if lg.pk in set(league_ids) and lg.pk not in mine
    ]


def scope_league_ids_of_data(tournament, data: dict) -> set[int]:
    """Every league a to-be-saved audience (``data``: ``audience``, else disciplines, leagues,
    teams) touches. Everyone touches every league; without an audience, nothing selected does."""
    leagues = list(tournament.leagues.all())
    a = data.get("audience")
    if a is not None:
        ids = a.league_ids(leagues)
        if ids is None:
            return {lg.pk for lg in leagues}
        found = set(ids) | {t.league_id for t in data.get("teams", ())}
        if a.teams:
            found |= set(
                Team.objects.filter(pk__in=a.teams, league__tournament=tournament).values_list(
                    "league_id", flat=True
                )
            )
        return found
    chosen = {lg.pk for lg in data.get("leagues", ())}
    chosen |= {t.league_id for t in data.get("teams", ())}
    wanted = set(data.get("disciplines", ()))
    chosen |= {lg.pk for lg in leagues if lg.league_type in wanted}
    if not (chosen or wanted or data.get("teams")):
        return {lg.pk for lg in leagues}
    return chosen


# --- Busy time -------------------------------------------------------------------------


def _blocking(tournament, start, end, *, include_try=True):
    """Scheduled events that keep teams, tables and people busy. "Info only" events and the
    venue-level kinds (read by ``lunch_events``) never do."""
    qs = (
        TeamEvent.objects.filter(tournament=tournament, status=TeamEvent.Status.SCHEDULED)
        .exclude(scheduling="info")
        .exclude(kind__in=VENUE_KINDS)
    )
    if start is not None:
        qs = qs.filter(ends_at__gt=start)
    if end is not None:
        qs = qs.filter(starts_at__lt=end)
    if not include_try:
        qs = qs.exclude(scheduling="try")
    return qs


#: What ``event_spans`` prefetches to know whom or what an event keeps busy.
_SPAN_LINKS = {
    "team": ("teams", "leagues"),
    "referee": ("teams", "leagues", "staff_referees", "staff_users"),
    "field": ("fields",),
}


def event_spans(
    tournament, by: str, *, start=None, end=None, include_try=True
) -> dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]]:
    """``{id: [(start, end, event name), ...]}`` in time order: what scheduled events keep busy.
    ``by`` says whose ids: ``"team"`` (the teams in the event's scope), ``"field"`` (the
    locations it holds) or ``"referee"`` (everyone its audience reaches: a referees section, one
    named referee, or the account they sign in with).

    Draft events block, cancelled ones do not. ``start``/``end`` keep only events overlapping
    that window; without ``include_try`` "Try to avoid" events are left out. A fixed number of
    queries however many events there are.
    """
    events = list(
        _blocking(tournament, start, end, include_try=include_try).prefetch_related(
            *_SPAN_LINKS[by]
        )
    )
    if by == "team":
        members = audiences(events)
    elif by == "field":
        members = {event.pk: event.field_ids for event in events}
    else:
        directory = Directory(tournament)
        members = {e.pk: people_reached(e, directory).referee_ids for e in events}
    spans: dict[int, list] = defaultdict(list)
    for event in events:
        for pk in members[event.pk]:
            spans[pk].append((event.starts_at, event.ends_at, event.name))
    return {pk: sorted(found) for pk, found in spans.items()}


def team_event_intervals(tournament, team_ids: Iterable[int]) -> dict[int, list[Span]]:
    """``event_spans`` of ``team_ids``, without the names."""
    spans = event_spans(tournament, "team")
    return {pk: [(s, e) for s, e, _ in spans[pk]] for pk in set(team_ids) & spans.keys()}


def events_overlapping(tournament, team_ids: Iterable[int], start, end) -> list[TeamEvent]:
    """Scheduled events that keep any of ``team_ids`` busy during ``[start, end)``."""
    wanted = set(team_ids)
    events = list(_blocking(tournament, start, end).prefetch_related("teams", "leagues"))
    members = audiences(events)
    return [event for event in events if members[event.pk] & wanted]


def seats_overlapping(tournament, user_ids: Iterable[int], start, end) -> list[tuple[str, int]]:
    """``[(item name, user id), ...]``: each scheduled item during ``[start, end)`` that keeps
    one of ``user_ids`` busy: seated on it (as an account or as the referee row of that account)
    or reached by its audience ("every soccer referee"), as ``event_spans`` keeps a referee
    off matches. One pair per person and item, so two people on one item are both named."""
    wanted = set(user_ids)
    if not wanted:
        return []
    events = list(
        _blocking(tournament, start, end).prefetch_related(
            "teams", "leagues", "staff_referees", "staff_users"
        )
    )
    directory = Directory(tournament)
    return [
        (event.name, user_id)
        for event in events
        for user_id in sorted(people_reached(event, directory).user_ids & wanted)
    ]
