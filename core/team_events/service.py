"""Team events (#435): who an event is for, who may change it, and busy time.

The shared vocabulary of the other team-event modules lives here too: the warning kinds,
``EventWarning``, ``Probe`` and the two exceptions a write raises (writes are in
``core.team_events.writes``, overlap warnings in ``core.team_events.overlaps``).

Busy time (``team_event_intervals``, ``field_event_intervals``): a scheduled event blocks its
teams and its table whatever its publish state (hosts plan in draft); a cancelled one never does.
Soccer imports this module, so it imports soccer and rescue only inside functions.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property

from django.db.models import prefetch_related_objects

from core import audience as audience_module
from core import audience_readers
from core.models import Team
from core.team_events.models import VENUE_KINDS, TeamEvent

audience_team_ids_in = audience_readers.team_ids_in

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

    def __post_init__(self):
        object.__setattr__(self, "text", str(self.text))  # callers may pass a lazy text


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
    #: What the other probes of the batch call this slot; empty: "another proposed calendar item".
    name: str = ""
    #: Does it keep its teams, table and people busy for the other probes (not "Info only")?
    blocks: bool = True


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
        if not event.audience:  # written with scope fields only: the old reading, no audience built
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
        a = event.audience
        covers = a.get("everyone") or a.get("disciplines")
        sections = [sec for sec in a.get("sections", ()) if sec.get("kind") == "teams"]
        if not covers and not any(sec.get("all") or sec.get("leagues") for sec in sections):
            # explicit teams only (or none): no need to read every team
            found[event.pk] = {t for sec in sections for t in sec.get("teams", ())}
            continue
        if rows is None:
            rows = _team_rows({e.tournament_id for e in events})
        found[event.pk] = audience_team_ids_in(a, rows, event.tournament_id)
    return found


def audience_team_ids(event: TeamEvent) -> set[int]:
    return audiences([event]).get(event.pk, set())


def event_league_ids(event: TeamEvent, *, leagues=None, team_league_ids=None) -> set[int]:
    """Every league the event touches: the leagues its audience names (its disciplines, teams,
    referee and volunteer sections included) and the leagues of its single teams. Everyone
    touches every league. Callers that have prefetched the tournament's leagues and event teams
    can pass them to avoid a query for each event."""
    if leagues is None:
        leagues = list(event.tournament.leagues.all())
    if not event.audience:  # the old reading of the scope fields
        ids = {league.pk for league in event.leagues.all()}
        if event.is_competition_wide:
            return {lg.pk for lg in leagues}
        ids |= {lg.pk for lg in leagues if lg.league_type in set(event.discipline_list)}
    else:
        ids = audience_readers.league_ids_in(event.audience, leagues)
        if ids is None:
            return {lg.pk for lg in leagues}
    if team_league_ids is None:
        team_league_ids = event.teams.values_list("league_id", flat=True)
    return set(ids) | set(team_league_ids)


def scope_league_ids(event: TeamEvent, leagues) -> frozenset[int] | None:
    """The leagues an item applies to (a venue-level event: blocked period, lunch, soft block,
    note; or any item's band on the calendar): ``None`` for everyone (and for an audience that
    names no league at all, only people), else the set. ``leagues`` are the tournament's."""
    if not event.audience:  # the old reading of the scope fields
        if event.is_competition_wide:
            return None
        wanted = set(event.discipline_list)
        ids = {lg.pk for lg in event.leagues.all()}
        return frozenset(ids | {lg.pk for lg in leagues if lg.league_type in wanted})
    a = event.audience
    ids = audience_readers.league_ids_in(a, leagues)
    if ids is None:
        return None
    if not ids and not any(sec.get("teams") for sec in a.get("sections", ())):
        return None if (a.get("people") or a.get("sections")) else frozenset()
    return frozenset(ids)


def calendar_league_ids(event: TeamEvent, leagues, team_league_ids) -> set[int] | None:
    """The leagues whose calendar draws the item (``core.team_events.feed``): ``None`` for a
    whole-competition item, which every calendar draws, else the leagues of its scope and of its
    single teams (``team_league_ids``). Empty for an audience of people only: no calendar draws
    it. ``leagues`` are the tournament's."""
    if event.is_competition_wide:
        return None
    return set(scope_league_ids(event, leagues) or ()) | set(team_league_ids)


def venue_events(tournament, kinds) -> list[tuple[TeamEvent, int | None]]:
    """``(event, league id or None)`` for every venue-level event of ``kinds``: an event
    for two leagues is two entries, one for the whole competition has league ``None``. What
    auto-place and the problem scan read as "blocks", "soft blocks" and "lunch windows"."""
    rows = (
        TeamEvent.objects.filter(
            tournament=tournament, kind__in=list(kinds), status=TeamEvent.Status.SCHEDULED
        )
        .prefetch_related("leagues")
        .order_by("starts_at", "pk")
    )
    leagues = list(tournament.leagues.all())
    found = []
    for event in rows:
        ids = scope_league_ids(event, leagues)
        for league_id in [None] if ids is None else sorted(ids):
            found.append((event, league_id))
    return found


def labelled_events(
    tournament, scheduling, *, without=frozenset()
) -> list[tuple[TeamEvent, int | None]]:
    """Like ``venue_events``, for every scheduled event whose scheduling is ``scheduling``
    (``avoid`` or ``try``), whatever its category, but the ones whose pk is in ``without``. An
    item scoped to single teams only has no league to block, so it adds no entry."""
    rows = (
        TeamEvent.objects.filter(
            tournament=tournament, status=TeamEvent.Status.SCHEDULED, scheduling=scheduling
        )
        .exclude(pk__in=without)
        .prefetch_related("leagues")
        .order_by("starts_at", "pk")
    )
    leagues = list(tournament.leagues.all())
    found = []
    for event in rows:
        ids = scope_league_ids(event, leagues)
        for league_id in [None] if ids is None else sorted(ids):
            found.append((event, league_id))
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


def can_see_drafts(staff, *, editable=()) -> bool:
    """Draft (staff only) events are for people who can edit a schedule, hosts included.
    Someone who may only view the schedule sees published events (decision Q6, 2026-11-05)."""
    return is_host(staff) or bool(editable)


def can_edit_event(staff, event: TeamEvent, *, editable=None) -> bool:
    """Hosts any event. Anyone else who may edit some league's schedule any event except one
    for the whole competition (C-CAL-1); an event that touches leagues they cannot schedule
    asks for a confirmation when they save it (``unschedulable_leagues``)."""
    if is_host(staff):
        return True
    if event.is_competition_wide:
        return False
    return bool(editable if editable is not None else editable_leagues(staff, event.tournament))


def unschedulable_leagues(staff, tournament, league_ids: Iterable[int], *, editable=None) -> list:
    """The leagues among ``league_ids`` the caller may not edit the schedule of: what a save
    must ask the caller to confirm. Hosts have none."""
    if is_host(staff):
        return []
    mine = {
        lg.pk for lg in (editable if editable is not None else editable_leagues(staff, tournament))
    }
    return [
        lg
        for lg in tournament.leagues.order_by("order", "abbrev")
        if lg.pk in set(league_ids) and lg.pk not in mine
    ]


def scope_league_ids_of_data(tournament, data: dict, leagues=None) -> set[int]:
    """Every league a to-be-saved audience (``data``: ``audience``, else disciplines, leagues,
    teams) touches. Everyone touches every league; without an audience, nothing selected does.
    ``leagues``: the tournament's, when the caller has read them."""
    if leagues is None:
        leagues = list(tournament.leagues.all())
    a = data.get("audience")
    if a is not None:
        ids = audience_readers.league_ids_in(a, leagues)
        if ids is None:
            return {lg.pk for lg in leagues}
        team_ids = {t for sec in a.get("sections", ()) for t in sec.get("teams", ())}
        found = set(ids) | {t.league_id for t in data.get("teams", ())}
        if team_ids:
            found |= set(
                Team.objects.filter(pk__in=team_ids, league__tournament=tournament).values_list(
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


def _blocking(tournament, start, end, *, include_try=True, without=frozenset()):
    """Scheduled events that keep teams, tables and people busy. "Info only" events and the
    venue-level kinds (read by ``venue_events``) never do. ``without``: pks to leave out, the
    events a plan is about to replace."""
    qs = (
        TeamEvent.objects.filter(tournament=tournament, status=TeamEvent.Status.SCHEDULED)
        .exclude(scheduling="info")
        .exclude(kind__in=VENUE_KINDS)
        .exclude(pk__in=without)
    )
    if start is not None:
        qs = qs.filter(ends_at__gt=start)
    if end is not None:
        qs = qs.filter(starts_at__lt=end)
    if not include_try:
        qs = qs.exclude(scheduling="try")
    return qs


def team_event_spans(
    tournament,
    team_ids: Iterable[int] | None = None,
    *,
    start=None,
    end=None,
    include_try=True,
    without=frozenset(),
) -> dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]]:
    """``{team id: [(start, end, event name), ...]}``: scheduled events keep a team busy.

    ``team_ids=None`` means every team. Draft events block, cancelled ones do not. A fixed
    number of queries however many events there are.
    """
    wanted = None if team_ids is None else set(team_ids)
    events = list(
        _blocking(
            tournament, start, end, include_try=include_try, without=without
        ).prefetch_related("teams", "leagues")
    )
    members = audiences(events)
    spans: dict[int, list] = defaultdict(list)
    for event in events:
        for team_id in members[event.pk]:
            if wanted is None or team_id in wanted:
                spans[team_id].append((event.starts_at, event.ends_at, event.name))
    for team_spans in spans.values():
        team_spans.sort()
    return dict(spans)


def staff_event_spans(
    tournament, referee_ids: Iterable[int] | None = None, *, start=None, end=None, include_try=True
) -> dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]]:
    """``{referee id: [(start, end, event name), ...]}``: scheduled events a referee is part of.

    A referee is part of an event when its audience reaches them (a referees section, one named
    referee) or the account they sign in with. Draft events
    count, cancelled ones do not. Auto-place keeps a referee off matches during these spans.
    """
    wanted = None if referee_ids is None else set(referee_ids)
    events = list(
        _blocking(tournament, start, end, include_try=include_try).prefetch_related(
            "teams", "leagues", "staff_referees", "staff_users"
        )
    )
    directory = audience_module.Directory(tournament)
    spans: dict[int, list] = defaultdict(list)
    for event in events:
        for referee_id in audience_readers.referee_ids(event, directory):
            if wanted is None or referee_id in wanted:
                spans[referee_id].append((event.starts_at, event.ends_at, event.name))
    for referee_spans in spans.values():
        referee_spans.sort()
    return dict(spans)


def field_event_spans(
    tournament,
    field_ids: Iterable[int] | None = None,
    *,
    start=None,
    end=None,
    include_try=True,
    without=frozenset(),
) -> dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]]:
    """``{field id: [(start, end, event name), ...]}``: tables held by a scheduled event."""
    wanted = None if field_ids is None else set(field_ids)
    qs = _blocking(tournament, start, end, include_try=include_try, without=without).filter(
        fields__isnull=False
    )
    if wanted is not None:
        qs = qs.filter(fields__in=wanted)
    spans: dict[int, list] = defaultdict(list)
    for field_id, starts_at, ends_at, name in qs.values_list(
        "fields", "starts_at", "ends_at", "name"
    ):
        if wanted is None or field_id in wanted:
            spans[field_id].append((starts_at, ends_at, name))
    for field_spans in spans.values():
        field_spans.sort()
    return dict(spans)


def team_event_intervals(
    tournament, team_ids: Iterable[int] | None = None, *, start=None, end=None, without=frozenset()
) -> dict[int, list[Span]]:
    """``team_event_spans`` without the names."""
    return {
        team_id: [(s, e) for s, e, _ in spans]
        for team_id, spans in team_event_spans(
            tournament, team_ids, start=start, end=end, without=without
        ).items()
    }


def field_event_intervals(
    tournament, field_ids: Iterable[int] | None = None, *, start=None, end=None
) -> dict[int, list[Span]]:
    """``field_event_spans`` without the names."""
    return {
        field_id: [(s, e) for s, e, _ in spans]
        for field_id, spans in field_event_spans(
            tournament, field_ids, start=start, end=end
        ).items()
    }


class BlockingEvents:
    """The scheduled events that keep teams and people busy during ``[start, end)``, read once
    (when first asked) and then asked about any number of spans inside it."""

    def __init__(self, tournament, start, end, *, exclude_pk=None):
        self.tournament = tournament
        self._rows = _blocking(tournament, start, end).exclude(pk=exclude_pk)

    @cached_property
    def _events(self) -> list[TeamEvent]:
        return list(self._rows.prefetch_related("teams", "leagues"))

    @cached_property
    def _teams(self) -> dict[int, set[int]]:
        return audiences(self._events)

    @cached_property
    def _users(self) -> dict[int, set[int]]:
        prefetch_related_objects(self._events, "staff_referees", "staff_users")
        directory = audience_module.Directory(self.tournament)
        return {event.pk: audience_readers.user_ids(event, directory) for event in self._events}

    def _during(self, start, end) -> list[TeamEvent]:
        return [e for e in self._events if e.starts_at < end and start < e.ends_at]

    def of_teams(self, team_ids: Iterable[int], start, end) -> list[TeamEvent]:
        """The events that keep any of ``team_ids`` busy during ``[start, end)``."""
        wanted = set(team_ids)
        return [event for event in self._during(start, end) if self._teams[event.pk] & wanted]

    def seating(self, user_ids: Iterable[int], start, end) -> list[tuple[str, int]]:
        """``[(item name, user id), ...]``: each event during ``[start, end)`` that keeps one of
        ``user_ids`` busy: seated on it (as an account or as the referee row of that account) or
        reached by its audience ("every soccer referee"), as ``staff_event_spans`` keeps a referee
        off matches. One pair per person and item, so two people on one item are both named."""
        wanted = set(user_ids)
        if not wanted:
            return []
        return [
            (event.name, user_id)
            for event in self._during(start, end)
            for user_id in sorted(self._users[event.pk] & wanted)
        ]


def events_overlapping(
    tournament, team_ids: Iterable[int], start, end, *, exclude_pk=None
) -> list[TeamEvent]:
    """Scheduled events that keep any of ``team_ids`` busy during ``[start, end)``."""
    events = BlockingEvents(tournament, start, end, exclude_pk=exclude_pk)
    return events.of_teams(team_ids, start, end)
