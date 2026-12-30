"""Game controllers' live updates (contract v1): check a body, find its match, store it, move
the match's live state, and hold a final for a host.

The referee phones (``soccer.services.live_events``) win: a controller moves ``LiveState``
only while no phone row exists, and a phone that starts later takes the row over.

Each update is the controller's whole state, so a lost one is made up for by the next. What
changed since the last one goes into the phones' event log (``_events_between``).

Storage: a session keeps one row, replaced by each newer update; a final also keeps its own.
"""

from __future__ import annotations

import copy
import datetime
import logging
import math
import uuid
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import F, Max, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.activity.audit import audit_context
from core.models import Field, League, Team
from core.models.hours import tournament_tz
from soccer.models import (
    ControllerUpdate,
    LiveEvent,
    LiveFeedToken,
    LiveState,
    Match,
    TeamAlias,
)
from soccer.models.live import CONTROLLER_KEY
from soccer.publish.snapshot import (
    another_team_played,
    cancelled_in_public,
    field_in_public,
    published_view,
    swapped,
)
from soccer.services import live_events, live_push
from soccer.services.match_writes import (
    SCHEDULED_WITH_TEAMS,
    commit_match_result_cas,
    completion_payload,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)
from soccer.services.swiss_auto_pair import auto_pair_next_round

logger = logging.getLogger(__name__)

VERSION = 1
STATES = ("pre", "running", "paused", "half_time", "finished")
SIDES = ("home", "away")
MAX_BODY = 64 * 1024
MAX_TEXT = 200
MAX_SEQ = 2**63 - 1  # ControllerUpdate.seq, a bigint
#: Sessions and finals of one token. A week of matches on every field needs a few hundred.
MAX_ROWS = 3000
MAX_GOALS = 32767  # LiveState.home/away, smallints
MAX_SECONDS = 10**6  # in milliseconds, LiveState.game_ms and remaining_ms stay in an int32


class TokenFull(Exception):
    """The token has stored ``MAX_ROWS`` updates; an organizer has to create another one."""


class OutsideToken(Exception):
    """The subject is a match the token may not post for (its league or field)."""


class _Reassigned(Exception):
    """A host assigned the session while its match was being looked up."""


# --- Checking the body --------------------------------------------------------------------


@dataclass(frozen=True)
class TeamRef:
    side: str | None
    name: str
    number: int | None


@dataclass
class Body:
    raw: dict
    source: str
    event_id: str
    session: str
    seq: int
    sent_at: datetime.datetime
    #: ``sent_at`` by the controller's own clock, which may be ahead, and when it arrived.
    clock_at: datetime.datetime
    arrived: datetime.datetime
    match_id: int | None
    match_code: str
    field_name: str
    teams: list[TeamRef]
    state: str
    period: str
    clock: dict
    final: bool
    home: int | None = None
    away: int | None = None


def _text(value, *, required=False, limit=MAX_TEXT):
    if value is None:
        return "" if not required else None
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        return None
    return value.strip()


def _int(value, *, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        return None
    return value


def _seconds(value) -> bool:
    """A clock reading: 0 or more seconds. Simulators count in fractions (rcssserver sends 7.9)."""
    return (
        not isinstance(value, bool) and isinstance(value, int | float) and 0 <= value < MAX_SECONDS
    )


def _unstorable(raw) -> bool:
    """Whether the body holds what Python reads as JSON but PostgreSQL cannot store: a NUL or
    half a surrogate pair in a key or text, ``NaN`` or an infinite number."""
    stack = [raw]
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            if "\x00" in value or any("\ud800" <= char <= "\udfff" for char in value):
                return True
        elif isinstance(value, float):
            if not math.isfinite(value):
                return True
        elif isinstance(value, dict):
            stack.extend(value.keys())
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


def parse(raw, arrived=None) -> tuple[Body | None, dict]:
    """``(body, {})`` for a valid v1 body, else ``(None, errors)`` in the referee API's shape."""
    arrived = arrived or timezone.now()
    if not isinstance(raw, dict):
        return None, {"__all__": ["malformed body"]}
    if _unstorable(raw):
        return None, {"__all__": ["holds a NUL, half a surrogate pair, NaN or an infinite number"]}
    errors: dict[str, list[str]] = {}

    def bad(key, message):
        errors.setdefault(key, []).append(message)

    if raw.get("v") != VERSION or isinstance(raw.get("v"), bool):
        bad("v", f"must be {VERSION}")
    source = _text(raw.get("source"), required=True, limit=80)
    if source is None:
        bad("source", "required, at most 80 characters")
    seq = _int(raw.get("seq"), maximum=MAX_SEQ)
    if seq is None:
        bad("seq", f"must be a whole number from 0 to {MAX_SEQ}")
    event_id = _text(raw.get("event_id"), required=True)
    session = ""
    if event_id is None:
        bad("event_id", f"required, at most {MAX_TEXT} characters")
    elif seq is not None:
        suffix = f"-{seq}"
        if not event_id.endswith(suffix) or len(event_id) == len(suffix):
            bad("event_id", "must be <source>-<session>-<seq>")
        else:
            session = event_id[: -len(suffix)]
    try:
        clock_at = parse_datetime(raw["sent_at"]) if isinstance(raw.get("sent_at"), str) else None
        if clock_at is not None:
            if timezone.is_naive(clock_at):
                clock_at = clock_at.replace(tzinfo=datetime.UTC)
            clock_at = clock_at.astimezone(datetime.UTC)
    except ValueError, OverflowError:  # a month 13; a time before year 1 in UTC
        clock_at = None
    # Go writes year 1 for a time that was never set; no page could show it in its zone.
    if clock_at is None or clock_at.year < 2000:
        bad("sent_at", "must be an ISO 8601 time after 1999")

    subject = raw.get("subject")
    match_id, match_code, field_name, teams = None, "", "", []
    if not isinstance(subject, dict):
        bad("subject", "required object")
    else:
        # Runs (Rescue, @Home) are not taken here [owner, 2026-12-24].
        if subject.get("kind") != "match":
            bad("subject", "kind must be match")
        match_id = subject.get("match_id")
        if match_id is not None and _int(match_id, maximum=MAX_SEQ) is None:
            bad("subject", "match_id must be the id of a loaded match")
        match_code = _text(subject.get("match_code"), limit=40)
        if match_code is None:
            bad("subject", "match_code must be text")
        field_name = _text(subject.get("field"), limit=80)
        if field_name is None:
            bad("subject", "field must be text")
        raw_teams = subject.get("teams", [])
        if not isinstance(raw_teams, list) or len(raw_teams) > 2:
            bad("subject", "teams must be a list of at most two")
            raw_teams = []
        for item in raw_teams:
            side = item.get("side") if isinstance(item, dict) else None
            name = _text(item.get("name"), limit=120) if isinstance(item, dict) else None
            number = item.get("number") if isinstance(item, dict) else None
            if (
                not isinstance(item, dict)
                or side not in (None, *SIDES)
                or name is None
                or (number is not None and _int(number, maximum=MAX_SEQ) is None)
            ):
                bad("subject", "each team has a name or a number; side is home or away")
                continue
            # A simulator reports its sides before the teams connect (rcssserver: name "").
            if name or number is not None:
                teams.append(TeamRef(side, name, number))
        if len({t.side for t in teams}) != len(teams):
            bad("subject", "the two teams need different sides")

    state = raw.get("state")
    if state not in STATES:
        bad("state", f"one of {', '.join(STATES)}")
    if raw.get("period") is not None and _text(raw.get("period"), limit=40) is None:
        bad("period", "must be text")
    clock = raw.get("clock")
    if clock is not None and (
        not isinstance(clock, dict)
        or any(
            clock.get(k) is not None and not _seconds(clock.get(k))
            for k in ("elapsed_s", "remaining_s")
        )
    ):
        bad("clock", f"elapsed_s and remaining_s are seconds, 0 to under {MAX_SECONDS}")
    final = raw.get("final", False)
    if not isinstance(final, bool):
        bad("final", "must be true or false")
    if raw.get("detail") is not None and not isinstance(raw.get("detail"), dict):
        bad("detail", "must be an object")

    home = away = None
    score = raw.get("score")
    if score is not None and not isinstance(score, dict):
        bad("score", "must be an object")
    elif isinstance(score, dict):
        home, away = score.get("home"), score.get("away")
        if any(v is not None and _int(v, maximum=MAX_GOALS) is None for v in (home, away)):
            bad("score", f"home and away are whole numbers from 0 to {MAX_GOALS}")

    if errors:
        return None, errors
    return Body(
        raw=raw,
        source=source,
        event_id=event_id,
        session=session,
        seq=seq,
        # A clock that runs ahead must not make every other session's updates look older.
        sent_at=min(clock_at, arrived),
        clock_at=clock_at,
        arrived=arrived,
        match_id=match_id,
        match_code=match_code,
        field_name=field_name,
        teams=teams,
        state=state,
        period=raw.get("period") or "",
        clock=clock or {},
        final=final,
        home=home,
        away=away,
    ), {}


# --- Finding the match ----------------------------------------------------------------------


@dataclass
class Resolved:
    match: Match | None = None
    swapped: bool = False

    @property
    def found(self):
        return self.match is not None


def team_in_league(league: League, ref: TeamRef) -> Team | None:
    """A host's alias (number, then name), else the team with exactly that name [INFERENCE:
    a controller's team number is its own registry's, e.g. SPL's, so it never falls back to the
    scoreboard's start number]."""
    aliases = TeamAlias.objects.filter(league=league).select_related("team")
    if ref.number is not None:
        alias = aliases.filter(external_number=ref.number).first()
        if alias is not None:
            return alias.team
    if ref.name:
        alias = aliases.filter(external_name__iexact=ref.name).first()
        if alias is not None:
            return alias.team
        return Team.objects.filter(league=league, name__iexact=ref.name).first()
    return None


def _field_named(token: LiveFeedToken, name: str) -> Field | None:
    if not name:
        return None
    return (
        Field.objects.filter(tournament=token.tournament)
        .filter(Q(name__iexact=name) | Q(short_name__iexact=name))
        .first()
    )


def _check_limits(token: LiveFeedToken, match: Match):
    if token.league_id is not None and match.stage.league_id != token.league_id:
        raise OutsideToken("this match is in another league than the token's")
    # The controller loads what is published; its match may have moved since.
    fields = (match.field_id, field_in_public(match))
    if token.field_id is not None and token.field_id not in fields:
        raise OutsideToken("this match is on another field than the token's")


def _in_match(match: Match, refs: list[TeamRef]) -> bool | None:
    """Whether the controller's teams are the match's; not if it got others after the controller
    loaded it. None when its names leave that open: the scoreboard does not know both."""
    found = [team_in_league(match.stage.league, ref) for ref in refs]
    known = {team.pk for team in found if team is not None}
    sides = {match.home_team_id, match.away_team_id}
    return known == sides or (None if known < sides else False)


def _sides(match: Match, refs: list[TeamRef], *, unknown: bool) -> bool:
    """Whether the controller's home is the scoreboard's away team; ``unknown`` when its team
    names do not say."""
    named = {ref.side: team_in_league(match.stage.league, ref) for ref in refs if ref.side}
    home, away = named.get("home"), named.get("away")
    sides = (match.home_team_id, match.away_team_id)
    if home is None or away is None or home == away or {home.pk, away.pk} != set(sides):
        return unknown
    return home.pk == match.away_team_id


def resolve(token: LiveFeedToken, body: Body) -> Resolved:
    """The contract's order: the ``match_id`` the controller loaded, or a ``match_code``; else the
    token's league + field + teams picks the earliest scheduled match; else nothing (stored
    unmatched). A named match that is not there, or has other teams, is not replaced by another
    one of the same teams: that one would get its result.

    Raises ``OutsideToken`` when what the body names is outside the token's league or field.
    """
    tournament = token.tournament
    if body.match_id is not None or body.match_code:
        named = {"pk": body.match_id} if body.match_id is not None else {"code": body.match_code}
        match = (
            Match.objects.select_related("stage__league", "home_team", "away_team")
            .filter(stage__league__tournament=tournament, **named)
            .first()
        )
        if match is None:
            return Resolved()
        _check_limits(token, match)
        if _in_match(match, body.teams) is False:
            return Resolved()
        return Resolved(match=match, swapped=_sides(match, body.teams, unknown=False))

    named_field = _field_named(token, body.field_name)
    if token.field_id is not None:
        if named_field is not None and named_field.pk != token.field_id:
            raise OutsideToken("the body names another field than the token's")
        field_id = token.field_id
    else:
        field_id = named_field.pk if named_field is not None else None
    # Without a name known here, a field cannot tell two matches of the same teams apart.
    guess = field_id is not None or not body.field_name

    if not body.teams:
        return Resolved()
    leagues = (
        [token.league]
        if token.league_id is not None
        else League.objects.filter(tournament=tournament, league_type=League.Type.SOCCER)
    )
    found: list[Resolved] = []
    for league in leagues:
        teams = []
        for ref in body.teams:
            team = team_in_league(league, ref)
            if team is None:
                break
            teams.append(team)
        else:
            hit = _match_for(league, teams, body.teams, field_id, guess=guess)
            if hit.found:
                found.append(hit)
    # Two leagues each with a candidate: the body does not say which one [INFERENCE].
    return found[0] if len(found) == 1 else Resolved()


def _match_for(league, teams, refs, field_id, *, guess) -> Resolved:
    """The earliest open match of the two teams; with ``guess`` off, only if it is the only one."""
    if len(teams) != 2 or teams[0].pk == teams[1].pk:
        return Resolved()
    ids = [t.pk for t in teams]
    candidates = Match.objects.select_related("stage__league", "home_team", "away_team").filter(
        stage__league=league,
        status=Match.Status.SCHEDULED,
        home_team_id__in=ids,
        away_team_id__in=ids,
    )
    if field_id is not None:
        candidates = candidates.filter(field_id=field_id)
    first = candidates.order_by(F("scheduled_start").asc(nulls_last=True), "number", "pk")[:2]
    if not first or (len(first) > 1 and not guess):
        return Resolved()
    return Resolved(match=first[0], swapped=_sides(first[0], refs, unknown=False))


def loadable_matches(token: LiveFeedToken) -> list[dict]:
    """The matches a controller can load, the next one first: published, both teams known, no
    result yet, within the token's league and field. Changes that wait for Publish stay hidden;
    a match whose teams changed comes back when they are published."""
    matches = Match.objects.published().filter(
        stage__league__tournament=token.tournament,
        status=Match.Status.SCHEDULED,
        home_team__isnull=False,
        away_team__isnull=False,
    )
    if token.league_id is not None:
        matches = matches.filter(stage__league=token.league_id)
    numbers, names = {}, {}
    for alias in TeamAlias.objects.filter(league__tournament=token.tournament):
        if alias.external_number is not None:
            numbers.setdefault(alias.team_id, alias.external_number)
        if alias.external_name:
            names.setdefault(alias.team_id, alias.external_name)
    tz = tournament_tz(token.tournament)

    def side(team):
        return {
            "id": team.pk,
            "name": team.name,
            "number": numbers.get(team.pk),
            "controller_name": names.get(team.pk),
        }

    working = {
        match.pk: match
        for match in matches.select_related("stage__league", "field", "home_team", "away_team")
        if not another_team_played(match)
        and not cancelled_in_public(match)
        and token.field_id in (None, field_in_public(match))
    }
    shown = sorted(
        published_view(working.values()),
        key=lambda m: (m.scheduled_start is None, m.scheduled_start or 0, m.number),
    )
    return [
        {
            "id": match.pk,
            "code": match.code,
            "league": match.stage.league.abbrev,
            "stage": match.stage.name,
            "field": match.field.name if match.field else None,
            "start": match.scheduled_start and match.scheduled_start.astimezone(tz).isoformat(),
            # A published "Winner of SF1" whose team is known by now has that team.
            "home": side(working[match.pk].home_team),
            "away": side(working[match.pk].away_team),
        }
        for match in shown
    ]


# --- Storing --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    status: str  # applied | stored_unmatched | duplicate | stale
    subject: str | None
    final: str | None = None  # "staged", only for a final


def _code(match: Match | None) -> str | None:
    return match.code if match is not None else None


def _newer_elsewhere(token: LiveFeedToken, match: Match, body: Body) -> bool:
    """Another session's shown update was sent after this one (a restarted controller, or a
    second device on the same match). A session's row is its newest update, so the sessions'
    rows are enough."""
    return (
        ControllerUpdate.objects.filter(
            match=match, status=ControllerUpdate.Status.APPLIED, is_final=False
        )
        .exclude(token=token, session=body.session)
        .filter(sent_at__gt=body.sent_at)
        .exists()
    )


def _stage_of(body: Body) -> str:
    """The controller's state and free-text period as one of ``LiveState.Stage``."""
    stage = LiveState.Stage
    period = body.period.lower()
    if body.state == "finished":
        return stage.FULL_TIME
    if body.state == "half_time":
        return stage.HALF_TIME
    if "shootout" in period or "penalt" in period:
        return stage.SHOOTOUT
    if body.state == "pre":
        return stage.PRE
    if "extra" in period or "overtime" in period:
        return stage.EXTRA_TIME
    if "second" in period:
        return stage.SECOND_HALF
    return stage.FIRST_HALF


def _ms(seconds) -> int | None:
    return None if seconds is None else round(seconds * 1000)


#: What a match is compared with that no controller has reported before.
_BEFORE_KICKOFF = LiveState(game_stage=LiveState.Stage.PRE, running=False, home=0, away=0)


def _events_between(before: LiveState, after: LiveState) -> list[tuple[str, dict]]:
    """The events, as the phones name them, that lead from one reading to the next. A score that
    moved by several goals is one event for its side: the readings say how many."""
    events = []
    for side in SIDES:
        goals = getattr(after, side) - getattr(before, side)
        if goals > 0:
            events.append(("goal", {"side": side, "automatic": False}))
        elif goals < 0:
            events.append(("goal_removed", {"side": side, "goal_id": None}))
    if after.game_stage != before.game_stage:
        ended = after.game_stage == LiveState.Stage.FULL_TIME
        events.append(("match_end", {}) if ended else ("stage_change", {"from": before.game_stage}))
    elif after.running != before.running:
        events.append(("clock_start" if after.running else "clock_stop", {}))
    return events


def _last_seq(match: Match, key: str, run: uuid.UUID) -> int:
    logged = LiveEvent.objects.filter(match=match, key=key, run=run)
    return logged.aggregate(last=Max("seq"))["last"] or 0


def _move_state(token: LiveFeedToken, body: Body, resolved: Resolved, assigned, now) -> None:
    """The update onto the match's live state, and what changed into the event log, unless a
    phone reports the match. ``assigned``: a host said that the session plays this match.

    Phones hold the tournament lock and controllers the match lock, so they do not exclude each
    other: PostgreSQL re-checks ``source`` after waiting on a phone's row, and the insert gives
    way to a phone's.
    """
    match = resolved.match
    home, away = (body.away, body.home) if resolved.swapped else (body.home, body.away)
    stage = _stage_of(body)
    reading = {
        "game_stage": stage,
        "game_ms": _ms(body.clock.get("elapsed_s")) or 0,
        "remaining_ms": _ms(body.clock.get("remaining_s")),
        "running": body.state == "running",
    }
    controller = LiveState.objects.filter(match=match, source=LiveState.Source.CONTROLLER)
    row = controller.select_for_update().first()
    before = copy.copy(row) if row else _BEFORE_KICKOFF
    if before.game_stage == LiveState.Stage.FULL_TIME and stage == LiveState.Stage.PRE:
        return  # The controller was reset for its next match; the final may still wait.
    key = f"{CONTROLLER_KEY}{token.pk}"
    run = uuid.uuid5(uuid.NAMESPACE_OID, f"{key}/{body.session}")
    # A controller reports the score only when it has one; keep the last known one otherwise.
    score = {
        "home": before.home if home is None else home,
        "away": before.away if away is None else away,
    }
    state = row or LiveState(match=match, source=LiveState.Source.CONTROLLER, running=False)
    if (state.key, state.run) != (key, run):
        state.key, state.run, state.lag = key, run, None  # another clock
        state.began_at = body.arrived
    teams = (match.home_team_id, match.away_team_id)
    if row is None or (
        (state.home_team_id, state.away_team_id) != teams
        and (assigned or _in_match(match, body.teams))
    ):
        state.home_team_id, state.away_team_id = teams
    state.home, state.away, state.seq = score["home"], score["away"], _last_seq(match, key, run)
    live_events.set_clock(state, reading, at=body.clock_at, sent_at=body.clock_at, now=body.arrived)
    after = LiveState(**reading, **score)
    events = [
        LiveEvent(
            match=match,
            event_id=uuid.uuid4(),
            key=key,
            run=run,
            seq=seq,
            type=event_type,
            data=data,
            # A controller's clock need not be right; its events are not kept back either.
            at=min(body.clock_at + state.lag, body.arrived),
            lag=datetime.timedelta(0),
            received_at=now,
            **reading,
            **score,
        )
        for seq, (event_type, data) in enumerate(_events_between(before, after), state.seq + 1)
    ]
    state.seq += len(events)
    if row:
        state.save()
    else:
        LiveState.objects.bulk_create([state], ignore_conflicts=True)
        # Controllers of a match are serialised by its lock: a controller row is this one.
        if not controller.exists():
            return
    if events:
        marker = {"source": "live_feed", "live_feed": {"token": token.pk, "session": body.session}}
        with audit_context(actor=token.created_by, additional_data=marker):
            live_events.log_events(events)
    live_push.push(match.pk)


def _same_subject(row: ControllerUpdate | None, body: Body) -> bool:
    """Whether ``body`` speaks of what the session's row did. A host's assignment or dismissal
    holds only so long: a session can outlive its match."""
    return row is not None and row.payload.get("subject") == body.raw.get("subject")


def _is_repeat(row: ControllerUpdate | None, body: Body, match: Match | None) -> bool:
    """Whether the session's last update was this final already. A controller that goes on
    sending its final state must not fill the organizers' list with it."""

    def decided(payload):
        return payload.get("score"), (payload.get("detail") or {}).get("shootout")

    return (
        _same_subject(row, body)
        and row.payload.get("final", False)
        and row.match_id == (match.pk if match is not None else None)
        and decided(row.payload) == decided(body.raw)
    )


def _kept(token: LiveFeedToken, row: ControllerUpdate | None, body: Body) -> Resolved | None:
    """The session's match, found earlier or assigned by a host, while it speaks of the same
    subject. Matching again would move on to the teams' next meeting once this one has a result.
    """
    if not _same_subject(row, body) or row.match is None:
        return None
    match = row.match
    if row.handled_by_id is None and _in_match(match, body.teams) is False:
        return None
    _check_limits(token, match)
    return Resolved(match=match, swapped=_sides(match, body.teams, unknown=row.swapped))


def ingest(token: LiveFeedToken, body: Body) -> Outcome:
    """Keep ``body`` as its session's newest update and move the live state; a final also keeps
    its own row, staged. A replay of the session's newest is a duplicate; an older one is stale
    and not kept (a final is kept, stale).

    Raises ``OutsideToken`` or ``TokenFull`` (403).
    """
    try:
        return _ingest(token, body)
    except IntegrityError, _Reassigned:
        # Another request stored the session's first row or this final in between, or a host
        # assigned the session. That is saved now, so the second try sees it.
        return _ingest(token, body)


def _ingest(token: LiveFeedToken, body: Body) -> Outcome:
    t = token.tournament
    updates = ControllerUpdate.objects.select_related("match__stage__league")
    if body.final:
        prior = updates.filter(token=token, event_id=body.event_id, is_final=True).first()
        if prior is not None:
            return Outcome("duplicate", _code(prior.match))
    # By token: a token limited to one league cannot reach another token's sessions.
    session = updates.filter(token=token, session=body.session, is_final=False)
    known = session.first()
    resolved = _kept(token, known, body) or resolve(token, body)
    with transaction.atomic():
        if resolved.found:
            # ``no_key``: a host who assigns holds the session's row and only refers to the match.
            locked = Match.objects.select_for_update(no_key=True).filter(pk=resolved.match.pk)
            is_open = locked.filter(status=Match.Status.SCHEDULED).exists()
        row = session.select_for_update(of=("self",)).first()
        if row is not None and body.seq == row.seq:
            return Outcome("duplicate", _code(row.match))
        if known is not None and row is not None and row.match_id != known.match_id:
            raise _Reassigned
        if not resolved.found:
            status = ControllerUpdate.Status.UNMATCHED
        elif (row is not None and body.seq < row.seq) or _newer_elsewhere(
            token, resolved.match, body
        ):
            status = ControllerUpdate.Status.STALE
        else:
            status = ControllerUpdate.Status.APPLIED
        now = timezone.now()
        fields = {
            "token": token,
            "event_id": body.event_id,
            "source": body.source,
            "seq": body.seq,
            "sent_at": body.sent_at,
            "payload": body.raw,
            "match": resolved.match,
            "swapped": resolved.swapped,
            "status": status,
        }
        is_repeat = body.final and _is_repeat(row, body, resolved.match)
        if (row is None or (body.final and not is_repeat)) and (
            ControllerUpdate.objects.filter(token=token).count() >= MAX_ROWS
        ):
            raise TokenFull
        # Another subject: the host's decision was about the previous match.
        reset = (
            {"final_state": ControllerUpdate.Final.NONE, "handled_by": None, "handled_at": None}
            if row is not None and not _same_subject(row, body)
            else {}
        )
        if row is None or body.seq > row.seq:
            # Only a newer update replaces the row, so it stays the session's newest.
            if row is None:
                ControllerUpdate.objects.create(tournament=t, session=body.session, **fields)
            else:
                session.filter(pk=row.pk).update(received_at=now, **fields, **reset)
            # With a result the pages show that. A controller that is reset for its next match
            # must not count the goals back.
            if status == ControllerUpdate.Status.APPLIED and is_open:
                assigned = row is not None and row.handled_by_id is not None and not reset
                _move_state(token, body, resolved, assigned, now)
        if not body.final:
            return Outcome(status, _code(resolved.match))
        if is_repeat:
            return Outcome(status, _code(resolved.match), final=ControllerUpdate.Final.STAGED)
        dismissed = (
            row is not None
            and row.final_state == ControllerUpdate.Final.DISMISSED
            and _same_subject(row, body)
            and status == ControllerUpdate.Status.UNMATCHED
        )
        ControllerUpdate.objects.create(
            tournament=t,
            session=body.session,
            is_final=True,
            final_state=(
                ControllerUpdate.Final.DISMISSED if dismissed else ControllerUpdate.Final.STAGED
            ),
            final_note=_staged_note(status),
            **fields,
        )
    # A final is never saved on arrival: the referee's confirmed submission wins over a feed
    # final, and a result the feed saved first would block it. A host confirms it instead.
    return Outcome(status, _code(resolved.match), final=ControllerUpdate.Final.STAGED)


def _unmatched_like(row: ControllerUpdate):
    """The session's unmatched rows on ``row``'s subject: its newest update and its finals."""
    return ControllerUpdate.objects.filter(
        token=row.token_id,
        session=row.session,
        status=ControllerUpdate.Status.UNMATCHED,
        payload__subject=row.payload["subject"],
    )


def unmatched_rows(tournament, limit: int) -> list[ControllerUpdate]:
    """What a host has to match: the unmatched sessions' newest updates, and the finals of
    sessions that have moved on to another subject since."""
    sessions = list(
        ControllerUpdate.objects.filter(
            tournament=tournament, status=ControllerUpdate.Status.UNMATCHED, is_final=False
        )
        .exclude(final_state=ControllerUpdate.Final.DISMISSED)
        .select_related("token")[:limit]
    )
    shown = {(row.token_id, row.session, row.subject_key) for row in sessions}
    finals = staged_finals(
        tournament=tournament, status=ControllerUpdate.Status.UNMATCHED
    ).select_related("token")[:limit]
    return sessions + [
        row for row in finals if (row.token_id, row.session, row.subject_key) not in shown
    ]


def assign_session(row: ControllerUpdate, match: Match, *, swapped: bool, host) -> None:
    """A host's match for an unmatched session: its unmatched rows on that subject and its later
    updates on it. ``swapped`` is the host's word on the sides, for team names not known here.
    Raises ``OutsideToken``: the later updates would be refused."""
    _check_limits(row.token, match)
    body, _ = parse(row.payload)
    rows = _unmatched_like(row)
    rows.filter(is_final=True).update(final_note="Assigned by a person; confirm to save it.")
    rows.update(
        match=match,
        status=ControllerUpdate.Status.APPLIED,
        swapped=_sides(match, body.teams, unknown=swapped),
        handled_by=host,
        handled_at=timezone.now(),
    )


def dismiss(row: ControllerUpdate, *, host) -> None:
    """A matched final alone; an unmatched update with everything unmatched its session sent on
    the subject, and the finals it still sends on it."""
    now = timezone.now()
    which = ControllerUpdate.objects.filter(pk=row.pk)
    if row.status == ControllerUpdate.Status.UNMATCHED:
        which = _unmatched_like(row)
    which.update(final_state=ControllerUpdate.Final.DISMISSED, handled_by=host, handled_at=now)


def _staged_note(status: str) -> str:
    if status == ControllerUpdate.Status.UNMATCHED:
        return "Not matched to a match yet."
    if status == ControllerUpdate.Status.STALE:
        return "Older than the last update already shown."
    return "The referee's result comes first; save this one only if none arrives."


def _stage(event: ControllerUpdate, note: str):
    event.final_state, event.final_note = ControllerUpdate.Final.STAGED, note
    ControllerUpdate.objects.filter(pk=event.pk).update(
        final_state=event.final_state, final_note=note
    )


def _played_by_others(event: ControllerUpdate, match: Match) -> bool:
    body, _ = parse(event.payload)
    if (found := _in_match(match, body.teams)) is not None:
        return not found
    live = LiveState.objects.filter(match=match).first()
    return live is not None and swapped(match, live.home_team_id, live.away_team_id)


def confirm_final(event: ControllerUpdate, *, host) -> bool:
    """A host saves a staged final soccer score as the match result, unless one is there.

    Only from SCHEDULED (``SCHEDULED_WITH_TEAMS`` in the CAS): a result the referee or anyone
    else entered is never overwritten; the final stays staged instead. The shoot-out goals in
    ``detail.shootout`` are not saved [pending: where shoot-out results go]. ``final_note`` says
    why it was not saved, or that the bracket after the match was not updated.
    Raises ``core.archive.TournamentArchived``.
    """
    score = event.score
    home, away = score.get("home"), score.get("away")
    match = Match.objects.select_related("stage__league__tournament").get(pk=event.match_id)
    if match.status != Match.Status.SCHEDULED:
        _stage(event, "The match already has a result; a person decides.")
        return False
    if match.home_team_id is None or match.away_team_id is None:
        _stage(event, "The match does not have both teams yet.")
        return False
    if home is None or away is None:
        _stage(event, "The final update has no score.")
        return False
    if event.handled_by_id is None and _played_by_others(event, match):
        _stage(event, "The match has other teams now than when it was played.")
        return False
    if event.swapped:
        home, away = away, home
    payload = completion_payload(match, home, away, "", host)
    errors = shadow_validate_match_payload(match, payload)
    if errors:
        _stage(event, "; ".join(m for msgs in errors.values() for m in msgs)[:200])
        return False
    marker = {
        "source": "live_feed",
        "live_feed": {"token": event.token_id, "event_id": event.event_id},
        "context": "gameplay",
        "context_match": {"id": match.pk, "code": match.code},
    }
    with audit_context(actor=host, additional_data=marker):
        saved = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=match.version,
            actor=host,
            extra_filters=SCHEDULED_WITH_TEAMS,
        )
        if not saved:
            _stage(event, "The match changed while saving; a person decides.")
            return False
        propagated = resolve_downstream_placeholders_best_effort(
            match, actor=host, expected_feeder_version=match.version
        )
        auto_pair_next_round(match, actor=host)
    event.final_state = ControllerUpdate.Final.CONFIRMED
    event.final_note = "" if propagated else f"The bracket after {match.code} was not updated."
    ControllerUpdate.objects.filter(pk=event.pk).update(
        final_state=event.final_state,
        final_note=event.final_note,
        handled_by=host,
        handled_at=timezone.now(),
    )
    return True


def staged_finals(**where):
    return ControllerUpdate.objects.filter(
        is_final=True, final_state=ControllerUpdate.Final.STAGED, **where
    ).order_by("-received_at", "-pk")
