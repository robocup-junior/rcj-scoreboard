"""Team events (#435): busy time, overlap warnings and every write.

Nothing here knows about views. Writers take the tournament row lock first (``lock_tournament``,
as ``change_schedule`` and auto-place do), so an event save and a schedule write never
interleave, and re-read ``is_archived`` on the locked row. A write that finds warnings (an
overlap with a game, a Rescue run or another event) raises ``TeamEventNeedsConfirmation``
unless ``confirm`` is set; a confirmed write is logged on the event.

Busy time (``team_event_intervals``, ``field_event_intervals``): a scheduled event blocks its
teams and its table whatever its publish state (hosts plan in draft); a cancelled one never does.
Soccer imports this module, so it imports soccer and rescue only inside functions.
"""

from __future__ import annotations

import copy
import datetime
import uuid
import zoneinfo
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import Q, prefetch_related_objects
from django.utils import timezone

from core import audience as audience_module
from core.archive import lock_tournament
from core.audit import log_change
from core.models import Field, Team, TeamContact, Tournament
from core.team_event_models import VENUE_KINDS, TeamEvent

audience_of = audience_module.effective
audience_team_ids_in = audience_module.team_ids_in

Span = tuple[datetime.datetime, datetime.datetime]

#: A Rescue run stores only its start; it lasts its round's slot length (``RescueRound.
#: slot_minutes``). A run with no round counts as this long.
RESCUE_RUN_WINDOW = datetime.timedelta(minutes=12)
#: The longest a round's slot can be (the model's cap), for the pre-filter on run starts.
_LONGEST_RUN = datetime.timedelta(minutes=480)
#: The longest soccer slot the pre-filter allows for; the exact end is checked afterwards.
_LONGEST_MATCH = datetime.timedelta(hours=3)
#: Warning lines shown at most (a whole-league event can overlap hundreds of games).
WARNING_LIMIT = 25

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
#: Minutes a team needs between two of its items unless the schedule template says otherwise
#: (``ScheduleTemplate.transition_minutes``, P-S16a).
DEFAULT_TRANSITION_MINUTES = 15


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
        ids = audience_module.league_ids_in(event.audience, leagues)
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
    ids = audience_module.league_ids_in(a, leagues)
    if ids is None:
        return None
    if not ids and not any(sec.get("teams") for sec in a.get("sections", ())):
        return None if (a.get("people") or a.get("sections")) else frozenset()
    return frozenset(ids)


def venue_events(tournament, kinds, *, day_range=None) -> list[tuple[TeamEvent, int | None]]:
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


def labelled_events(tournament, scheduling) -> list[tuple[TeamEvent, int | None]]:
    """Like ``venue_events``, for every scheduled event whose scheduling is ``scheduling``
    (``avoid`` or ``try``), whatever its category. An item scoped to single teams only has no
    league to block, so it adds no entry."""
    rows = (
        TeamEvent.objects.filter(tournament=tournament, status=TeamEvent.Status.SCHEDULED)
        .prefetch_related("leagues")
        .order_by("starts_at", "pk")
    )
    leagues = list(tournament.leagues.all())
    found = []
    for event in rows:
        if event.scheduling != scheduling:
            continue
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


def scope_league_ids_of_data(tournament, data: dict) -> set[int]:
    """Every league a to-be-saved audience (``data``: ``audience``, else disciplines, leagues,
    teams) touches. Everyone touches every league; without an audience, nothing selected does."""
    leagues = list(tournament.leagues.all())
    a = data.get("audience")
    if a is not None:
        ids = audience_module.league_ids_in(a, leagues)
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


def _blocking(tournament, start, end, *, include_try=True):
    """Scheduled events that keep teams, tables and people busy. "Info only" events and the
    venue-level kinds (read by ``venue_events``) never do."""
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


def team_event_spans(
    tournament, team_ids: Iterable[int] | None = None, *, start=None, end=None, include_try=True
) -> dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]]:
    """``{team id: [(start, end, event name), ...]}``: scheduled events keep a team busy.

    ``team_ids=None`` means every team. Draft events block, cancelled ones do not. A fixed
    number of queries however many events there are.
    """
    wanted = None if team_ids is None else set(team_ids)
    events = list(
        _blocking(tournament, start, end, include_try=include_try).prefetch_related(
            "teams", "leagues"
        )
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
        for referee_id in audience_module.referee_ids(event, directory):
            if wanted is None or referee_id in wanted:
                spans[referee_id].append((event.starts_at, event.ends_at, event.name))
    for referee_spans in spans.values():
        referee_spans.sort()
    return dict(spans)


def field_event_spans(
    tournament, field_ids: Iterable[int] | None = None, *, start=None, end=None, include_try=True
) -> dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]]:
    """``{field id: [(start, end, event name), ...]}``: tables held by a scheduled event."""
    qs = _blocking(tournament, start, end, include_try=include_try).filter(fields__isnull=False)
    if field_ids is not None:
        qs = qs.filter(fields__in=list(field_ids))
    spans: dict[int, list] = defaultdict(list)
    for field_id, starts_at, ends_at, name in qs.values_list(
        "fields", "starts_at", "ends_at", "name"
    ):
        if field_ids is None or field_id in set(field_ids):
            spans[field_id].append((starts_at, ends_at, name))
    for field_spans in spans.values():
        field_spans.sort()
    return dict(spans)


def team_event_intervals(
    tournament, team_ids: Iterable[int] | None = None, *, start=None, end=None
) -> dict[int, list[Span]]:
    """``team_event_spans`` without the names."""
    return {
        team_id: [(s, e) for s, e, _ in spans]
        for team_id, spans in team_event_spans(tournament, team_ids, start=start, end=end).items()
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


def events_overlapping(
    tournament, team_ids: Iterable[int], start, end, *, exclude_pk=None
) -> list[TeamEvent]:
    """Scheduled events that keep any of ``team_ids`` busy during ``[start, end)``."""
    wanted = set(team_ids)
    events = list(
        _blocking(tournament, start, end)
        .exclude(pk=exclude_pk)
        .prefetch_related("teams", "leagues")
    )
    members = audiences(events)
    return [event for event in events if members[event.pk] & wanted]


def seats_overlapping(tournament, user_ids: Iterable[int], start, end) -> list[tuple[str, int]]:
    """``[(item name, user id), ...]``: each seat that keeps one of ``user_ids`` busy during
    ``[start, end)`` on a scheduled item, as an account or as the referee row of that account.
    One pair per seat, so two people on one item are both named."""
    from core.team_event_models import TeamEventReferee, TeamEventUser

    wanted = list(user_ids)
    items = _blocking(tournament, start, end)
    pairs = list(
        TeamEventUser.objects.filter(teamevent__in=items, user_id__in=wanted).values_list(
            "teamevent__name", "user_id"
        )
    )
    pairs += TeamEventReferee.objects.filter(
        teamevent__in=items, referee__user_id__in=wanted
    ).values_list("teamevent__name", "referee__user_id")
    return list(dict.fromkeys(pairs))


# --- Warnings --------------------------------------------------------------------------


def _hhmm(moment, tz) -> str:
    return f"{moment.astimezone(tz):%H:%M}"


def _span_label(start, end, tz) -> str:
    return f"{_hhmm(start, tz)}-{_hhmm(end, tz)}"


def _clash(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def run_end(run) -> datetime.datetime:
    """When a Rescue run ends: its start plus its round's slot length."""
    window = (
        datetime.timedelta(minutes=run.round.slot_minutes)
        if run.round_id is not None
        else RESCUE_RUN_WINDOW
    )
    return run.start_time + window


@dataclass(frozen=True)
class Person:
    """Someone running an event: a referee row, an account, or both (one person)."""

    key: str
    name: str
    referee_id: int | None
    email: str
    user_id: int | None = None


def staff_people(tournament, referee_ids: Iterable[int], user_ids: Iterable[int]) -> dict:
    """``{("r", pk) | ("u", pk): Person}`` for the given referees and accounts.

    An account that is also a referee of this tournament is the same person as that referee,
    so one ``Person`` answers to both keys.
    """
    from core.models import User
    from soccer.models import Referee

    referee_ids, user_ids = set(referee_ids), set(user_ids)
    if not referee_ids and not user_ids:
        return {}
    referees = list(
        Referee.objects.filter(
            Q(pk__in=referee_ids) | Q(user_id__in=user_ids), tournament=tournament
        ).select_related("user")
    )
    found = {}
    for ref in referees:
        email = ((ref.user.email if ref.user_id else ref.login_email) or "").strip().lower()
        person = Person(
            f"r{ref.pk}",
            f"{ref.first_name} {ref.last_name}".strip(),
            ref.pk,
            email,
            ref.user_id,
        )
        found[("r", ref.pk)] = person
        if ref.user_id:
            found[("u", ref.user_id)] = person
    for user in User.objects.filter(pk__in=user_ids):
        if ("u", user.pk) not in found:
            label = user.get_full_name() or user.email
            found[("u", user.pk)] = Person(
                f"u{user.pk}", label, None, (user.email or "").lower(), user.pk
            )
    return found


def _probe_people(probe: Probe, people: dict) -> list[Person]:
    chosen = {
        people[key]
        for key in [("r", pk) for pk in probe.staff_referee_ids]
        + [("u", pk) for pk in probe.staff_user_ids]
        if key in people
    }
    return sorted(chosen, key=lambda person: (person.name, person.key))


def overlap_warnings(
    tournament, probes: list[Probe], directory=None, *, compare_probes=False
) -> dict[object, list[EventWarning]]:
    """Warnings per probe key: games, Rescue runs and other events in the way.

    Everything is read in a handful of queries for all the probes together, so a series of
    150 slots is as cheap as one event.
    """
    from rescue.models import RescueRun
    from soccer.models import Match
    from soccer.scheduling import effective_match_duration

    result: dict[object, list[EventWarning]] = {probe.key: [] for probe in probes}
    if not probes:
        return result
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    lo = min(p.starts_at - p.transition for p in probes)
    hi = max(p.ends_at + p.transition for p in probes)
    team_ids = set().union(*(p.team_ids for p in probes))
    field_ids = set().union(*(p.field_ids for p in probes))
    people = staff_people(
        tournament,
        set().union(*(p.staff_referee_ids for p in probes)),
        set().union(*(p.staff_user_ids for p in probes)),
    )
    # A person running an event who is also a team's contact has that team's games and runs
    # of their own.
    own_teams: dict[str, set[int]] = defaultdict(set)
    emails = {person.email: person for person in people.values() if person.email}
    if emails:
        from django.db.models.functions import Lower

        for team_id, email in (
            TeamContact.objects.filter(team__league__tournament=tournament)
            .annotate(lowered=Lower("email"))
            .filter(lowered__in=list(emails))
            .values_list("team_id", "lowered")
        ):
            own_teams[emails[email].key].add(team_id)
    own_team_ids = set().union(*own_teams.values()) if own_teams else set()
    watched_teams = team_ids | own_team_ids
    staff_referee_ids = {p.referee_id for p in people.values() if p.referee_id is not None}
    names = dict(Team.objects.filter(pk__in=watched_teams).values_list("pk", "name"))
    field_names = dict(Field.objects.filter(pk__in=field_ids).values_list("pk", "name"))

    games = []
    if watched_teams or field_ids or staff_referee_ids:
        games = list(
            Match.objects.filter(
                stage__league__tournament=tournament,
                scheduled_start__gte=lo - _LONGEST_MATCH,
                scheduled_start__lt=hi,
                is_bye=False,
            )
            .filter(
                Q(home_team_id__in=watched_teams)
                | Q(away_team_id__in=watched_teams)
                | Q(field_id__in=field_ids)
                | Q(match_referees__referee_id__in=staff_referee_ids)
            )
            .distinct()
            .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
            )
        )
    runs = (
        list(
            RescueRun.objects.filter(
                stage__league__tournament=tournament,
                team_id__in=watched_teams,
                start_time__gte=lo - _LONGEST_RUN,
                start_time__lt=hi,
            )
            .exclude(status=RescueRun.Status.CANCELLED)
            .select_related("round")
        )
        if watched_teams
        else []
    )
    assigned: dict[int, set[int]] = defaultdict(set)
    if staff_referee_ids and games:
        from soccer.models import MatchReferee

        for match_id, referee_id in MatchReferee.objects.filter(
            match_id__in=[m.pk for m in games], referee_id__in=staff_referee_ids
        ).values_list("match_id", "referee_id"):
            assigned[match_id].add(referee_id)
    events = list(
        _blocking(tournament, lo, hi).prefetch_related(
            "teams", "leagues", "staff_referees", "staff_users", "fields"
        )
    )
    members = audiences(events)
    directory = directory or audience_module.Directory(tournament)

    for probe in probes:
        out = result[probe.key]
        crew = _probe_people(probe, people)
        for match in games:
            start = match.scheduled_start
            end = start + effective_match_duration(match)
            if not _clash(probe.starts_at, probe.ends_at, start, end):
                pad = probe.transition
                close = probe.team_ids & {match.home_team_id, match.away_team_id}
                if pad and close and _clash(probe.starts_at - pad, probe.ends_at + pad, start, end):
                    after = start >= probe.ends_at
                    gap = int(
                        (
                            (start - probe.ends_at) if after else (probe.starts_at - end)
                        ).total_seconds()
                        // 60
                    )
                    for team_id in sorted(close, key=names.get):
                        out.append(
                            EventWarning(
                                TEAM_TRANSITION,
                                f"{names[team_id]} has {match.code} at {_span_label(start, end, tz)}, "
                                f"{gap} min {'after' if after else 'before'} this slot "
                                f"(transition {int(pad.total_seconds() // 60)} min)",
                            )
                        )
                continue
            label = f"{match.code} at {_span_label(start, end, tz)}"
            for team_id in sorted(
                probe.team_ids & {match.home_team_id, match.away_team_id}, key=names.get
            ):
                out.append(EventWarning(TEAM_GAME, f"{names[team_id]} plays {label}"))
            if match.field_id is not None and match.field_id in probe.field_ids:
                out.append(
                    EventWarning(FIELD_GAME, f"{field_names[match.field_id]} is used by {label}")
                )
            for person in crew:
                if person.referee_id in assigned.get(match.pk, ()):
                    out.append(EventWarning(STAFF_REFEREEING, f"{person.name} referees {label}"))
                elif {match.home_team_id, match.away_team_id} & own_teams.get(person.key, set()):
                    out.append(EventWarning(STAFF_GAME, f"{person.name}'s team plays {label}"))
        for run in runs:
            for person in crew:
                if run.team_id in own_teams.get(person.key, ()) and _clash(
                    probe.starts_at, probe.ends_at, run.start_time, run_end(run)
                ):
                    out.append(
                        EventWarning(
                            STAFF_GAME,
                            f"{person.name}'s team {names[run.team_id]} has a Rescue run "
                            f"at {_hhmm(run.start_time, tz)}",
                        )
                    )
            if run.team_id in probe.team_ids and _clash(
                probe.starts_at,
                probe.ends_at,
                run.start_time,
                run_end(run),
            ):
                out.append(
                    EventWarning(
                        TEAM_RUN,
                        f"{names[run.team_id]} has a Rescue run at {_hhmm(run.start_time, tz)}",
                    )
                )
        for event in events:
            if event.pk == probe.exclude_pk or not _clash(
                probe.starts_at, probe.ends_at, event.starts_at, event.ends_at
            ):
                continue
            label = f"{event.name} at {_span_label(event.starts_at, event.ends_at, tz)}"
            for team_id in sorted(probe.team_ids & members[event.pk], key=names.get):
                out.append(EventWarning(TEAM_EVENT, f"{names[team_id]} is also in {label}"))
            for shared in sorted(probe.field_ids & event.field_ids, key=field_names.get):
                out.append(EventWarning(FIELD_EVENT, f"{field_names[shared]} is held by {label}"))
            referee_ids = audience_module.referee_ids(event, directory)
            user_ids = audience_module.user_ids(event, directory)
            for person in crew:
                if person.referee_id in referee_ids or (
                    person.user_id is not None and person.user_id in user_ids
                ):
                    out.append(EventWarning(STAFF_EVENT, f"{person.name} also runs {label}"))
        for other in probes if compare_probes else ():
            if other is probe or not _clash(
                probe.starts_at, probe.ends_at, other.starts_at, other.ends_at
            ):
                continue
            label = f"another proposed calendar item at {_span_label(other.starts_at, other.ends_at, tz)}"
            for team_id in sorted(probe.team_ids & other.team_ids, key=names.get):
                out.append(EventWarning(TEAM_EVENT, f"{names[team_id]} is also in {label}"))
            for shared in sorted(probe.field_ids & other.field_ids, key=field_names.get):
                out.append(EventWarning(FIELD_EVENT, f"{field_names[shared]} is held by {label}"))
            other_crew = _probe_people(other, people)
            for person in crew:
                if person in other_crew:
                    out.append(EventWarning(STAFF_EVENT, f"{person.name} also runs {label}"))
    return result


def conflict_count(tournament, events: list[TeamEvent]) -> dict[int, int]:
    """``{event pk: number of overlap warnings}`` for the host list's conflicts column."""
    members = audiences(events)
    directory = audience_module.Directory(tournament)
    probes = [
        Probe(
            key=event.pk,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            team_ids=frozenset(members[event.pk] if event.warns else ()),
            field_ids=event.field_ids,
            exclude_pk=event.pk,
            staff_referee_ids=frozenset(audience_module.referee_ids(event, directory)),
            staff_user_ids=frozenset(audience_module.user_ids(event, directory)),
        )
        for event in events
        if not event.is_cancelled and not event.is_info and not event.is_venue
    ]
    return {
        key: len(found) for key, found in overlap_warnings(tournament, probes, directory).items()
    }


def summarise(warnings: list[EventWarning], limit: int = WARNING_LIMIT) -> list[str]:
    """Display lines: duplicates dropped, and a "and N more" line past ``limit``."""
    seen, lines = set(), []
    for item in warnings:
        if item.text not in seen:
            seen.add(item.text)
            lines.append(item.text)
    if len(lines) > limit:
        lines = [*lines[:limit], f"... and {len(lines) - limit} more"]
    return lines


# --- The audience in a to-be-saved item ------------------------------------------------


def with_audience(tournament, data: dict) -> dict:
    """``data`` with the scope columns written from its ``audience`` (rows for ``disciplines``,
    ``leagues``, ``teams``, ``staff_referees`` and ``staff_users``) and the shared directory
    under ``_directory``. Data without an audience (an API call, a test) is returned as it is
    and its audience is mirrored from its columns when it is written. Idempotent."""
    a = data.get("audience")
    if a is None or "_directory" in data:
        return data
    from core.models import User
    from soccer.models import Referee

    d = audience_module.Directory(tournament)
    cols = audience_module.scope_columns(a, d)
    out = dict(data)
    out["_directory"] = d
    out["disciplines"] = cols["disciplines"]
    out["leagues"] = [d.leagues[i] for i in cols["league_ids"]]
    out["teams"] = (
        list(Team.objects.filter(pk__in=cols["team_ids"]).select_related("league"))
        if cols["team_ids"]
        else []
    )
    out["staff_referees"] = (
        list(Referee.objects.filter(pk__in=cols["referee_ids"], tournament=tournament))
        if cols["referee_ids"]
        else []
    )
    out["staff_users"] = (
        list(User.objects.filter(pk__in=cols["user_ids"])) if cols["user_ids"] else []
    )
    return out


def _directory_of(tournament, data):
    d = data.get("_directory")
    if d is None:
        d = data["_directory"] = audience_module.Directory(tournament)
    return d


# --- Validation ------------------------------------------------------------------------

_LINKS = ("leagues", "teams", "staff_referees", "staff_users", "fields")


def _check(tournament, data, *, event=None) -> list[str]:
    """Hard rules, checked under the lock against the rows as they are now."""
    errors = []
    starts, ends = data["starts_at"], data["ends_at"]
    if starts is None or ends is None or timezone.is_naive(starts) or timezone.is_naive(ends):
        errors.append("Enter a start and an end time.")
    elif ends <= starts:
        errors.append("The calendar item must end after it starts.")
    pitches = list(data.get("fields", ()))
    if any(p.tournament_id != tournament.pk for p in pitches):
        errors.append("Choose a field of this tournament.")
    for name, label in (("leagues", "league"), ("teams", "team")):
        for row in data.get(name, ()):
            owner = row.tournament_id if name == "leagues" else row.league.tournament_id
            if owner != tournament.pk:
                errors.append(f"A {label} outside this tournament cannot be added.")
                break
    for row in data.get("staff_referees", ()):
        if row.tournament_id != tournament.pk:
            errors.append("A referee outside this tournament cannot be added.")
            break
    kind = data.get("kind", getattr(event, "kind", TeamEvent.Kind.OTHER))
    if kind in ("blocked", "lunch", "soft") and data.get("teams"):
        errors.append(
            "An Avoid or Try to avoid calendar item applies to the whole tournament, to Soccer, Rescue "
            "or OnStage, or to a league, not to single teams."
        )
    for name in data.get("disciplines", ()):
        if name not in TeamEvent.Discipline.values:
            errors.append("Unknown choice of Soccer, Rescue or OnStage.")
            break
    if kind == TeamEvent.Kind.LUNCH and starts is not None and not timezone.is_naive(starts):
        errors += _lunch_clash(tournament, data, event)
    return errors


def _lunch_clash(tournament, data, event) -> list[str]:
    """Two lunch windows on one day clash when both cover every league or share a league."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = data["starts_at"].astimezone(tz).date()
    leagues = list(tournament.leagues.all())
    if data.get("audience") is not None:
        found = audience_module.league_ids_in(data["audience"], leagues, teams_only=True)
        wanted_all = found is None
        chosen = set(found or ())
    else:
        chosen = {lg.pk for lg in data.get("leagues", ())}
        chosen |= {lg.pk for lg in leagues if lg.league_type in set(data.get("disciplines", ()))}
        wanted_all = not (chosen or data.get("disciplines") or data.get("teams"))
    others = TeamEvent.objects.filter(
        tournament=tournament, kind=TeamEvent.Kind.LUNCH, status=TeamEvent.Status.SCHEDULED
    ).prefetch_related("leagues")
    if event is not None:
        others = others.exclude(pk=event.pk)
    for other in others:
        if other.starts_at.astimezone(tz).date() != day:
            continue
        theirs = scope_league_ids(other, leagues)
        shared = chosen & (theirs or set())
        if (wanted_all and theirs is None) or shared:
            where = (
                ", ".join(sorted(lg.abbrev for lg in leagues if lg.pk in shared))
                if shared
                else "all leagues"
            )
            return [f"There is already a lunch window on this day for {where}."]
    return []


def date_warnings(tournament, starts_at, ends_at) -> list[EventWarning]:
    """Setup days exist, so a day outside the tournament's dates is a warning, not an error."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    first, last = starts_at.astimezone(tz).date(), ends_at.astimezone(tz).date()
    if first < tournament.start_date or last > tournament.end_date:
        return [
            EventWarning(
                OUTSIDE_DATES,
                f"This is outside the tournament's dates "
                f"({tournament.start_date:%d %b} to {tournament.end_date:%d %b}).",
            )
        ]
    return []


def table_warnings(data) -> list[EventWarning]:
    """Several tables: an event rarely spans tables, so say so (asks for the confirmation)."""
    count = len(list(data.get("fields", ())))
    if count > 1:
        return [
            EventWarning(MANY_TABLES, f"Calendar items rarely span fields: this one holds {count}.")
        ]
    return []


def _probe(tournament, data, *, key=None, exclude_pk=None) -> Probe:
    ids = set()
    referees, users = (), ()
    counts = data.get("kind") not in VENUE_KINDS and data.get("scheduling") != "info"
    a = data.get("audience")
    if a is not None:
        if counts:
            d = _directory_of(tournament, data)
            ids = audience_module.team_ids_in(a, _team_rows([tournament.pk]), tournament.pk)
            referees = audience_module.referee_ids(a, d, tournament)
            users = audience_module.user_ids(a, d, tournament)
    else:
        if counts:
            ids = scope_team_ids(
                _team_rows([tournament.pk]),
                disciplines=data.get("disciplines", ()),
                league_ids=[league.pk for league in data.get("leagues", ())],
                team_ids=[team.pk for team in data.get("teams", ())],
            )
        referees = [r.pk for r in data.get("staff_referees", ())]
        users = [u.pk for u in data.get("staff_users", ())]
    pitches = list(data.get("fields", ()))
    return Probe(
        key=key,
        starts_at=data["starts_at"],
        ends_at=data["ends_at"],
        team_ids=frozenset(ids),
        field_ids=frozenset(p.pk for p in pitches),
        exclude_pk=exclude_pk,
        staff_referee_ids=frozenset(referees),
        staff_user_ids=frozenset(users),
    )


_PLAIN = (
    "name",
    "kind",
    "categories",
    "starts_at",
    "ends_at",
    "staff",
    "public",
    "status",
    "series",
    "scheduling",
    "grid_after",
    "custom_start",
)


def _confirmation_note(warnings) -> str:
    return "; ".join(summarise(warnings, 5))


# --- Writers ---------------------------------------------------------------------------


def save_team_event(
    tournament: Tournament,
    data: dict,
    *,
    event: TeamEvent | None = None,
    confirm: bool = False,
) -> TeamEvent:
    """Create (``event=None``) or update one event.

    ``data`` holds the plain fields (``name`` ... ``custom_start``), ``disciplines`` (a list of
    ``TeamEvent.Discipline`` values) and the four link lists. The scope is the disciplines,
    leagues and teams together; none of them is the whole competition. Raises ``TournamentArchived``, ``TeamEventError`` or ``TeamEventNeedsConfirmation``;
    nothing is written then.
    """
    with transaction.atomic():
        lock_tournament(tournament.pk)
        data = with_audience(tournament, {**data})
        if location := _new_room(tournament, data):
            data["fields"] = [*(f for f in data.get("fields", ()) if f != location), location]
        if event is not None:
            event = TeamEvent.objects.get(pk=event.pk, tournament=tournament)
        if errors := _check(tournament, data, event=event):
            raise TeamEventError(errors)
        warnings = []
        if data.get("status", getattr(event, "status", None)) != TeamEvent.Status.CANCELLED:
            probe = _probe(tournament, data, key="one", exclude_pk=event.pk if event else None)
            warnings = overlap_warnings(tournament, [probe])["one"]
            warnings += date_warnings(tournament, data["starts_at"], data["ends_at"])
        warnings += table_warnings(data)
        if warnings and not confirm:
            raise TeamEventNeedsConfirmation(warnings)
        return _write_event(tournament, data, event, warnings)


def _new_room(tournament, data: dict):
    """Take ``new_room`` (a typed room name) out of ``data``: the location of that name, made a
    room when there is none yet (``core.locations.room``), or ``None``. Called under the lock,
    so a write that ends in a warning or an error leaves no room behind."""
    from core.locations import room

    name = (data.pop("new_room", "") or "").strip()
    return room(tournament, name) if name else None


def _write_event(tournament, data, event, warnings) -> TeamEvent:
    """Write one event (under the lock, checked) and log a confirmed warning on it."""
    creating = event is None
    if creating:
        event = TeamEvent(tournament=tournament)
    for name in _PLAIN:
        if name in data:
            setattr(event, name, data[name])
    if "disciplines" in data:
        event.disciplines = ",".join(data["disciplines"])
    event.scheduling_chosen = "scheduling" in data
    event.public_chosen = "public" in data
    if data.get("audience") is not None:
        event.audience = data["audience"]
    event.full_clean(exclude=["series", "external_ref"])
    event.save()
    _set_links(event, data, creating=creating)
    if data.get("audience") is None:
        _mirror_audience(event)
    if warnings:
        log_change(
            event,
            action=LogEntry.Action.UPDATE,
            changes={"confirmed_overlap": ["", _confirmation_note(warnings)]},
        )
    return event


def transition_of(tournament) -> datetime.timedelta:
    """The clear time a team needs between two of its items (``transition_minutes`` of the
    schedule template once P-S16a is in; 15 minutes until then)."""
    template = getattr(tournament, "schedule_template", None)
    minutes = getattr(template, "transition_minutes", None) or DEFAULT_TRANSITION_MINUTES
    return datetime.timedelta(minutes=minutes)


def band_warnings(tournament, items: list[dict], league_ids_of) -> dict[object, list[EventWarning]]:
    """``{key: warnings}``: an item inside an Avoid period (red) or a Try to avoid period (amber)
    that applies to a league of the item. ``items`` carry ``key``, ``starts_at``, ``ends_at``;
    ``league_ids_of(item)`` the leagues it is for."""
    from core.team_event_models import AVOID, TRY_TO_AVOID

    bands = [
        (AVOID_BAND, "Avoid period", e, lg) for e, lg in labelled_events(tournament, AVOID)
    ] + [
        (TRY_BAND, "Try to avoid period", e, lg)
        for e, lg in labelled_events(tournament, TRY_TO_AVOID)
    ]
    found: dict[object, list[EventWarning]] = {item["key"]: [] for item in items}
    for item in items:
        mine = league_ids_of(item)
        for kind, word, band, league_id in bands:
            if league_id is not None and league_id not in mine:
                continue
            if _clash(item["starts_at"], item["ends_at"], band.starts_at, band.ends_at):
                text = f"Inside the {word} {band.name}"
                if EventWarning(kind, text) not in found[item["key"]]:
                    found[item["key"]].append(EventWarning(kind, text))
    return found


def probe_items(tournament, form_data: dict, items: list[dict], exclude_pk=None):
    """The warnings of a batch of proposed items, per item index: the overlap check (games, runs,
    events, tables, people) with the transition time, plus the Avoid and Try to avoid periods.

    ``form_data`` is the shared form (name, kind, scope lists ...); an item is
    ``{"start", "end", "tables": [Field], "team": Team | None}``."""
    transition = transition_of(tournament)
    form_data = with_audience(tournament, form_data)
    probes, band_items, scopes = [], [], {}
    for i, item in enumerate(items):
        data = {
            **form_data,
            "starts_at": item["start"],
            "ends_at": item["end"],
            "fields": item.get("tables", []),
        }
        if item.get("team") is not None:
            data["teams"] = [item["team"]]
            data["leagues"], data["disciplines"] = [], []
            if data.get("audience") is not None:
                data["audience"] = audience_module.for_team(
                    data["audience"], item["team"].pk, item["team"].league.league_type
                )
        probe = _probe(tournament, data, key=i, exclude_pk=exclude_pk)
        probes.append(
            Probe(
                key=i,
                starts_at=probe.starts_at,
                ends_at=probe.ends_at,
                team_ids=probe.team_ids,
                field_ids=probe.field_ids,
                staff_referee_ids=probe.staff_referee_ids,
                staff_user_ids=probe.staff_user_ids,
                transition=transition,
                exclude_pk=exclude_pk,
            )
        )
        band_items.append({"key": i, "starts_at": item["start"], "ends_at": item["end"]})
        scopes[i] = scope_league_ids_of_data(tournament, data)
    found = overlap_warnings(tournament, probes, compare_probes=True)
    bands = band_warnings(tournament, band_items, lambda it: scopes[it["key"]])
    return {i: found[i] + bands[i] for i in found}


def save_team_events(
    tournament: Tournament, form_data: dict, items: list[dict], *, confirm: bool = False
) -> list[TeamEvent]:
    """The one write path of the Add events screen (and of a drag, a series, the Breaks step):
    create one draft event per item under one lock, with one overlap check for the whole batch.

    Raises ``TeamEventNeedsConfirmation`` listing every warning once unless ``confirm``;
    ``TeamEventError`` for a hard error. Nothing is written then ("Cancel writes none").
    Items of one batch share a ``series`` id when there are several."""
    if not items:
        raise TeamEventError(["There is nothing to add."])
    with transaction.atomic():
        lock_tournament(tournament.pk)
        form_data = with_audience(tournament, {**form_data})
        if location := _new_room(tournament, form_data):
            items = [
                {
                    **item,
                    "tables": [*(t for t in item.get("tables", []) if t != location), location],
                }
                for item in items
            ]
        datas = []
        for item in items:
            data = {
                **form_data,
                "starts_at": item["start"],
                "ends_at": item["end"],
                "fields": list(item.get("tables", form_data.get("fields", []))),
            }
            if item.get("name"):
                data["name"] = item["name"]
            elif item.get("team") is not None:
                data["name"] = f"{form_data.get('name', 'Calendar item')}: {item['team'].name}"[
                    :120
                ]
            if item.get("team") is not None:
                data["teams"] = [item["team"]]
                data["leagues"], data["disciplines"] = [], []
                if data.get("audience") is not None:
                    data["audience"] = audience_module.for_team(
                        data["audience"], item["team"].pk, item["team"].league.league_type
                    )
            if errors := _check(tournament, data):
                raise TeamEventError(errors)
            datas.append(data)
        flat = probe_items(tournament, form_data, items)
        warnings: list[EventWarning] = []
        for i in sorted(flat):
            warnings += [w for w in flat[i] if w not in warnings]
        for data in datas:
            warnings += [w for w in table_warnings(data) if w not in warnings]
            warnings += [
                w
                for w in date_warnings(tournament, data["starts_at"], data["ends_at"])
                if w not in warnings
            ]
        if warnings and not confirm:
            raise TeamEventNeedsConfirmation(warnings)
        series = str(uuid.uuid4()) if len(datas) > 1 else ""
        created = []
        for data in datas:
            if series:
                data["series"] = series
            created.append(_write_event(tournament, data, None, warnings))
        return created


def _mirror_audience(event) -> None:
    """The audience of an event saved with scope fields only (an API call, a test)."""
    from core import audience

    mirrored = audience.from_scope(
        disciplines=event.discipline_list,
        leagues=event.leagues.all(),
        teams=event.teams.select_related("league"),
        referees=event.staff_referees.all(),
        users=event.staff_users.all(),
    )
    if mirrored != event.audience:
        event.audience = mirrored
        event.save(update_fields=["audience"])


_SEATS = {"staff_users": "user", "staff_referees": "referee"}


def _set_links(event, data, *, creating):
    roles = data.get("staff_roles")
    for name in _LINKS:
        if name not in data:
            continue
        manager = getattr(event, name)
        if roles is None or name not in _SEATS:
            manager.set(data[name])
            continue
        # A new seat row is created with its role, so its CREATE entry says it.
        wanted = {obj.pk: obj for obj in data[name]}
        have = set(manager.values_list("pk", flat=True))
        if gone := have - set(wanted):
            manager.remove(*gone)
        by_role = defaultdict(list)
        for pk, obj in wanted.items():
            if pk not in have:
                by_role[roles.get(f"{_SEATS[name]}:{pk}", "")].append(obj)
        for role, objs in by_role.items():
            manager.add(*objs, through_defaults={"role": role})
    if roles is not None:
        _set_roles(event, roles)


def _set_roles(event, roles: dict) -> None:
    """Each linked person's role on the item (``{"user:<id>": role}``; anyone else is a named
    person without a seat, role ""). A changed role is its own audited row update."""
    for name, kind in (("staff_users", "user"), ("staff_referees", "referee")):
        through = getattr(TeamEvent, name).through
        column = "user_id" if kind == "user" else "referee_id"
        for row in through.objects.filter(teamevent=event):
            role = roles.get(f"{kind}:{getattr(row, column)}", "")
            if row.role != role:
                row.role = role
                row.save(update_fields=["role"])


def set_cancelled(tournament, event: TeamEvent, *, cancelled: bool) -> TeamEvent:
    """Cancel an event (teams are told; it stops blocking) or put it back."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        event = TeamEvent.objects.get(pk=event.pk, tournament=tournament)
        event.status = TeamEvent.Status.CANCELLED if cancelled else TeamEvent.Status.SCHEDULED
        event.save(update_fields=["status", "updated_at"])
        return event


def change_lines(event: TeamEvent, tz) -> list[str]:
    """What differs between the working values and the published snapshot, in words ("moved
    08:15 -> 08:30"): the status line of the edit screen."""
    snap = event.without_seats(event.published_snapshot)
    if snap is None:
        return []
    from django.utils.dateparse import parse_datetime

    def local(raw):
        return parse_datetime(raw).astimezone(tz)

    now = event.publish_snapshot()
    lines = []
    if snap.get("name") != now["name"]:
        lines.append(f"renamed {snap.get('name')} -> {now['name']}")
    if "categories" in snap and snap["categories"] != now["categories"]:
        lines.append("category changed")
    if snap.get("start") != now["start"]:
        old, new = local(snap["start"]), local(now["start"])
        fmt = "%H:%M" if old.date() == new.date() else "%a %H:%M"
        lines.append(f"moved {old:{fmt}} -> {new:{fmt}}")
    if snap.get("end") != now["end"]:
        lines.append(f"now ends {local(now['end']):%H:%M}")
    if snap.get("tables") != now["tables"]:
        lines.append("location changed")
    if snap.get("status") != now["status"]:
        lines.append("cancelled" if now["status"] == TeamEvent.Status.CANCELLED else "reinstated")
    if snap.get("public") != now["public"]:
        lines.append("now public" if now["public"] else "no longer public")
    if (snap.get("audience") is not None and snap.get("audience") != now["audience"]) or (
        snap.get("audience") is None
        and (snap.get("scope") != now["scope"] or snap.get("people") != now["people"])
    ):
        lines.append("who it is for changed")
    return lines


def still_seen_by(event: TeamEvent) -> str:
    """Who still sees the published values: the kinds of people the published audience names."""
    a = (event.published_snapshot or {}).get("audience") or {}
    if a.get("everyone") and not a.get("teams_only"):
        return "Everyone"
    words = []
    kinds = {sec.get("kind") for sec in a.get("sections", ())} | (
        {"teams"} if a.get("disciplines") or a.get("everyone") else set()
    )
    for kind, word in (("teams", "Teams"), ("referees", "Referees"), ("volunteers", "Volunteers")):
        if kind in kinds:
            words.append(word)
    if a.get("people"):
        words.append("The people named")
    return " and ".join(words) or "People"


def restore_from_snapshot(event: TeamEvent, snapshot: dict) -> None:
    """Write the published values back as the working values (the one write path: lock, audit,
    scope columns). Called by ``publish_state.discard``."""
    from django.utils.dateparse import parse_datetime

    tournament = event.tournament
    audience = snapshot.get("audience") or audience_module.seen(
        event, audience_module.Directory(tournament)
    )
    table_ids = snapshot.get("tables", ())
    data = {
        "name": snapshot["name"],
        "kind": snapshot.get("kind", event.kind),
        "categories": snapshot.get("categories", event.categories),
        "starts_at": parse_datetime(snapshot["start"]),
        "ends_at": parse_datetime(snapshot["end"]),
        "fields": list(Field.objects.filter(tournament=tournament, pk__in=table_ids)),
        "staff": event.staff,
        "public": snapshot.get("public", event.public),
        "status": snapshot.get("status", event.status),
        "scheduling": event.scheduling,
        "grid_after": event.grid_after,
        "custom_start": event.custom_start,
        "audience": audience,
    }
    # Seats are staff information, never published: discarding keeps who is seated.
    from core import people

    seats = {
        **{f"user:{r.user_id}": r.role for r in event.teameventuser_set.all() if r.role},
        **{f"referee:{r.referee_id}": r.role for r in event.teameventreferee_set.all() if r.role},
    }
    if seats:
        data["audience"] = people.with_people(audience, list(seats))
        data["staff_roles"] = seats
    save_team_event(tournament, data, event=event, confirm=True)


def discard_texts(event: TeamEvent, tz) -> tuple[str, str]:
    """``(replaces, by)`` for the discard confirmation: each differing value as it is now and as
    people see it."""
    snap = event.without_seats(event.published_snapshot)
    if snap is None:
        return "", ""
    from django.utils.dateparse import parse_datetime

    now = event.publish_snapshot()
    directory = audience_module.Directory(event.tournament)
    table_names = dict(
        Field.objects.filter(pk__in=set(snap.get("tables", ())) | set(now["tables"])).values_list(
            "pk", "name"
        )
    )

    def when(raw):
        return f"{parse_datetime(raw).astimezone(tz):%a %H:%M}"

    def tables(ids):
        return ", ".join(table_names.get(i, str(i)) for i in ids) or "no location"

    def people(audience_json):
        if not audience_json:
            return "nobody"
        lines = audience_module.resolve(event.tournament, audience_json, directory).lines
        return "; ".join(lines) or "nobody"

    fields = [
        ("name", "name", lambda v: f"“{v}”"),
        ("categories", "category", lambda v: ", ".join(v or ())),
        ("start", "start", when),
        ("end", "end", when),
        ("tables", "location", tables),
        ("status", "status", lambda v: v),
        ("public", "public", lambda v: "yes" if v else "no"),
    ]
    replaces, by = [], []
    for key, label, fmt in fields:
        if key in snap and snap.get(key) != now[key]:
            replaces.append(f"{label} {fmt(now[key])}")
            by.append(f"{label} {fmt(snap.get(key))}")
    old = snap.get("audience") or audience_module.seen(event, directory)
    if seated := event.seat_keys():  # a legacy snapshot's seen audience has today's seats
        from core.people import without_people

        old = without_people(old, seated)
    if old != now["audience"]:
        replaces.append(f"who it is for: {people(now['audience'])}")
        by.append(f"who it is for: {people(old)}")
    return "; ".join(replaces), "; ".join(by)


def discard_changes(tournament, event: TeamEvent) -> list[str]:
    """ "Discard the change": the working values go back to what people see. Returns what was
    different, in words; an event with nothing to discard is left alone."""
    from core import publish_state

    with transaction.atomic():
        lock_tournament(tournament.pk)
        event = TeamEvent.objects.get(pk=event.pk, tournament=tournament)
        return publish_state.discard(event)


def delete_team_event(tournament, event: TeamEvent) -> None:
    with transaction.atomic():
        lock_tournament(tournament.pk)
        TeamEvent.objects.get(pk=event.pk, tournament=tournament).delete()


def event_can_publish(event: TeamEvent) -> bool:
    """A cancelled draft has never been visible and has no cancellation to publish."""
    return event.status != TeamEvent.Status.CANCELLED or event.published_at is not None


def publish_events(
    tournament, events: Iterable[TeamEvent], action: str = "publish"
) -> list[TeamEvent]:
    """Publish, republish or take back events (``core.publish_state``), each checked like a
    save: refuses the whole batch if an event that is not a venue event has no place or table."""
    from core import publish_state

    with transaction.atomic():
        lock_tournament(tournament.pk)
        pks = [e.pk for e in events]
        rows = list(
            TeamEvent.objects.filter(pk__in=pks, tournament=tournament)
            .prefetch_related("leagues", "teams", "staff_referees", "staff_users", "fields")
            .order_by("pk")
        )
        errors = []
        if action != publish_state.UNPUBLISH:
            for row in rows:
                if not event_can_publish(row):
                    errors.append(f"{row.name}: a cancelled draft cannot be published.")
                if not row.is_venue and not row.field_ids:
                    errors.append(f"{row.name}: no location or field yet.")
        if errors:
            raise TeamEventError(errors)
        changed = publish_state.set_published(rows, action)
        if action != publish_state.UNPUBLISH and changed:
            # The first publish in a tournament sends the contacts' welcome mail (Q6a).
            from core.notifications.optin import after_publish

            after_publish(tournament)
        return changed


# --- Series generator ------------------------------------------------------------------


@dataclass
class SeriesPlan:
    slots: list[tuple[Team, datetime.datetime, datetime.datetime]] = field(default_factory=list)
    warnings: dict[int, list[EventWarning]] = field(default_factory=dict)

    @property
    def flat_warnings(self) -> list[EventWarning]:
        return [w for index in sorted(self.warnings) for w in self.warnings[index]]


def plan_series(
    tournament,
    teams: list[Team],
    *,
    start,
    slot_minutes: int,
    gap_minutes: int = 0,
    field=None,
    staff_referees=(),
    staff_users=(),
) -> SeriesPlan:
    """One slot per team, ``slot_minutes`` long and ``slot_minutes + gap_minutes`` apart.

    Real elapsed time: a slot across a daylight-saving change is still that many minutes.
    """
    if slot_minutes < 1:
        raise TeamEventError(["A slot must be at least a minute long."])
    utc = datetime.UTC
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    begin = start.astimezone(utc)
    plan = SeriesPlan()
    for index, team in enumerate(teams):
        slot_start = begin + datetime.timedelta(minutes=index * (slot_minutes + gap_minutes))
        slot_end = slot_start + datetime.timedelta(minutes=slot_minutes)
        plan.slots.append((team, slot_start.astimezone(tz), slot_end.astimezone(tz)))
    probes = [
        Probe(
            key=index,
            starts_at=s,
            ends_at=e,
            team_ids=frozenset({team.pk}),
            field_ids=frozenset([field.pk]) if field else frozenset(),
            staff_referee_ids=frozenset(r.pk for r in staff_referees),
            staff_user_ids=frozenset(u.pk for u in staff_users),
        )
        for index, (team, s, e) in enumerate(plan.slots)
    ]
    plan.warnings = {k: v for k, v in overlap_warnings(tournament, probes).items() if v}
    return plan


def create_series(
    tournament: Tournament,
    teams: list[Team],
    *,
    name: str,
    kind: str,
    start,
    slot_minutes: int,
    gap_minutes: int = 0,
    field=None,
    staff: str = "",
    staff_referees=(),
    staff_users=(),
    confirm: bool = False,
) -> list[TeamEvent]:
    """Create one draft event per team, sharing a ``series`` id. All or none."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        if not teams:
            raise TeamEventError(["Choose at least one team."])
        for team in teams:
            if team.league.tournament_id != tournament.pk:
                raise TeamEventError(["A team outside this tournament cannot be added."])
        if field is not None and field.tournament_id != tournament.pk:
            raise TeamEventError(["Choose a field of this tournament."])
        for ref in staff_referees:
            if ref.tournament_id != tournament.pk:
                raise TeamEventError(["A referee outside this tournament cannot be added."])
        plan = plan_series(
            tournament,
            teams,
            start=start,
            slot_minutes=slot_minutes,
            gap_minutes=gap_minutes,
            field=field,
            staff_referees=staff_referees,
            staff_users=staff_users,
        )
        if plan.warnings and not confirm:
            raise TeamEventNeedsConfirmation(plan.flat_warnings)
        series = str(uuid.uuid4())
        created = []
        for index, (team, slot_start, slot_end) in enumerate(plan.slots):
            event = TeamEvent(
                tournament=tournament,
                name=f"{name}: {team.name}"[:120],
                kind=kind,
                starts_at=slot_start,
                ends_at=slot_end,
                staff=staff,
                series=series,
            )
            event.full_clean(exclude=["external_ref"])
            event.save()
            event.teams.set([team])
            if field is not None:
                event.fields.set([field])
            if staff_referees:
                event.staff_referees.set(staff_referees)
            if staff_users:
                event.staff_users.set(staff_users)
            if index in plan.warnings:
                log_change(
                    event,
                    action=LogEntry.Action.UPDATE,
                    changes={
                        "confirmed_overlap": ["", _confirmation_note(plan.warnings[index])],
                    },
                )
            created.append(event)
        return created


# --- Reading for display ---------------------------------------------------------------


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
            view.audience = audience_module.with_seats(event, snap["audience"])
        else:
            if event.tournament_id not in directories:
                directories[event.tournament_id] = audience_module.Directory(event.tournament)
            view.audience = audience_module.seen(event, directories[event.tournament_id])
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
        in audience_module.resolve(tournament, audience_module.effective(event), directory).teams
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
    rows = rows.order_by("starts_at", "pk")
    if not wanted and user_id is None:
        return []
    directory = audience_module.Directory(tournament)
    rows = list(rows) if include_draft else published_view(rows)
    mine = [
        event
        for event in rows
        if not event.is_venue
        and (
            wanted & audience_module.referee_ids(event, directory)
            or (user_id is not None and user_id in audience_module.user_ids(event, directory))
        )
    ]
    return mine


def public_events(tournament):
    """Published, public and not cancelled: what the public schedule's "Other events" lists."""
    rows = (
        TeamEvent.objects.filter(tournament=tournament, published_at__isnull=False)
        .prefetch_related("leagues", "teams", "fields")
        .order_by("starts_at", "pk")
    )
    return [e for e in published_view(rows) if e.public and not e.is_cancelled and not e.is_venue]


# --- The CatiGoal import ---------------------------------------------------------------


def import_fingerprint(name, starts_at, ends_at, where) -> str:
    """What an import last wrote into an event; a different value now means a hand edit.
    ``where`` is ``loc:<ids>`` of its locations (``fpv`` 2), or the place text (older imports)."""
    import hashlib

    utc = datetime.UTC
    text = f"{name}|{starts_at.astimezone(utc).isoformat()}|{ends_at.astimezone(utc).isoformat()}|{where}"
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16]


def _where(locations) -> str:
    return "loc:" + ",".join(str(pk) for pk in sorted(f.pk for f in locations))


def _same_place(a: str, b: str) -> bool:
    return " ".join(a.split()).lower() == " ".join(b.split()).lower()


def write_imported_event(
    tournament, *, number, name, starts_at, ends_at, place, leagues, teams, ref
) -> str:
    """Create or update the event of CatiGoal entry ``number``; one of ``created``, ``updated``,
    ``conflict`` (hand-edited since the last import, left alone) or ``unchanged``.

    The caller holds the tournament lock (the import's own transaction). New events are
    internal drafts (kind interview); an update touches only name, time and location, never the
    audience or visibility, so teams a host attached stay. ``place`` names a location: an
    existing one of that name, else a new room (``core.locations.room``), made only when the
    entry is created or updated.
    """
    from core.locations import room

    wanted = " ".join(place.split())
    found = (
        Field.objects.filter(tournament=tournament, name__iexact=wanted).order_by("pk").first()
        if wanted
        else None
    )
    existing = next(
        (
            e
            for e in TeamEvent.objects.filter(tournament=tournament)
            if (e.external_ref or {}).get("catigoal", {}).get("number") == number
        ),
        None,
    )

    def written(locations):
        fp = import_fingerprint(name, starts_at, ends_at, _where(locations))
        return {"catigoal": {**ref, "number": number, "fp": fp, "fpv": 2}}

    locations = [found] if found else []
    if existing is None:
        locations = [room(tournament, wanted)] if wanted else []
        event = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            starts_at=starts_at,
            ends_at=ends_at,
            external_ref=written(locations),
            # An imported entry that names no league and no team would otherwise be read as
            # an event for the whole competition: it stays a note until a host sets its scope.
            scheduling="" if (leagues or teams) else "info",
        )
        event.fields.set(locations)
        event.leagues.set(leagues)
        event.teams.set(teams)
        return "created"
    old = existing.external_ref["catigoal"]
    held = list(existing.fields.all())
    if old.get("fpv") == 2:
        untouched = old.get("fp") == import_fingerprint(
            existing.name, existing.starts_at, existing.ends_at, _where(held)
        )
    else:
        # Older imports hashed the place text; the migration made it a location whose name may
        # differ in case or spaces only, which is no hand edit.
        label = existing.place_label
        texts = {label, *([place] if _same_place(place, label) else [])}
        untouched = old.get("fp") in {
            import_fingerprint(existing.name, existing.starts_at, existing.ends_at, t)
            for t in texts
        }
    if not untouched:
        return "conflict"
    same = (
        (existing.name, existing.starts_at, existing.ends_at) == (name, starts_at, ends_at)
        and (bool(found) or not wanted)
        and [f.pk for f in held] == [f.pk for f in locations]
    )
    if same:
        if old.get("last_published") != ref.get("last_published") or old.get("fpv") != 2:
            existing.external_ref = written(held)
            existing.save(update_fields=["external_ref", "updated_at"])
        return "unchanged"
    if wanted and not found:
        locations = [room(tournament, wanted)]
    existing.name, existing.starts_at, existing.ends_at = name, starts_at, ends_at
    existing.external_ref = written(locations)
    existing.save()
    existing.fields.set(locations)
    return "updated"


def publish_notice(tournament, events) -> dict | None:
    """What publishing tells people, or ``None`` (notifications off, or not installed)."""
    try:
        from core.team_events_notify import affected_recipients
    except ImportError:  # the notification system (#184) is not part of this build
        return None
    return affected_recipients(tournament, events)
