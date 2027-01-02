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
from django.db.models import Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.activity.audit import audit_context
from core.models import Team
from core.models.hours import tournament_tz
from soccer.models import (
    ControllerUpdate,
    LiveEvent,
    LiveFeedToken,
    LiveState,
    Match,
)
from soccer.models.live import CONTROLLER_KEY
from soccer.publish.snapshot import (
    another_team_played,
    cancelled_in_public,
    field_in_public,
    public_teams,
    published_view,
    turned,
)
from soccer.services import live_events, live_push, live_teams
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
MAX_BODY = 64 * 1024
MAX_TEXT = 200
MAX_SOURCE = 80
MAX_SEQ = 2**63 - 1  # ControllerUpdate.seq, a bigint
#: Sessions and finals of one token. A week of matches on every field needs a few hundred.
MAX_ROWS = 3000
MAX_GOALS = 32767  # LiveState.home/away, smallints
OTHER_TEAMS = (
    "Other teams played than planned. Choose who gets which goals, or enter the result by hand."
)
MAX_SECONDS = 10**6  # in milliseconds, LiveState.game_ms and remaining_ms stay in an int32


class TokenFull(Exception):
    """The token has stored ``MAX_ROWS`` updates; an organizer has to create another one."""


class OutsideToken(Exception):
    """The subject is outside the token's league or field."""


class NoMatch(Exception):
    """The tournament has no such match (or team)."""


# --- Checking the body --------------------------------------------------------------------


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
    match_id: int
    #: The teams on the controller's home and away side.
    teams: tuple[int, int]
    state: str
    period: str
    clock: dict
    final: bool
    home: int | None = None
    away: int | None = None


def text(value, *, required=False, limit=MAX_TEXT):
    if value is None:
        return "" if not required else None
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        return None
    return value.strip()


def whole(value, *, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        return None
    return value


def _seconds(value) -> bool:
    """A clock reading: 0 or more seconds. Simulators count in fractions (rcssserver sends 7.9)."""
    return (
        not isinstance(value, bool) and isinstance(value, int | float) and 0 <= value < MAX_SECONDS
    )


def unstorable(raw) -> bool:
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
    if unstorable(raw):
        return None, {"__all__": ["holds a NUL, half a surrogate pair, NaN or an infinite number"]}
    errors: dict[str, list[str]] = {}

    def bad(key, message):
        errors.setdefault(key, []).append(message)

    if raw.get("v") != VERSION or isinstance(raw.get("v"), bool):
        bad("v", f"must be {VERSION}")
    source = text(raw.get("source"), required=True, limit=MAX_SOURCE)
    if source is None:
        bad("source", f"required, at most {MAX_SOURCE} characters")
    seq = whole(raw.get("seq"), maximum=MAX_SEQ)
    if seq is None:
        bad("seq", f"must be a whole number from 0 to {MAX_SEQ}")
    event_id = text(raw.get("event_id"), required=True)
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
    ids = [
        whole(subject.get(key), maximum=MAX_SEQ) if isinstance(subject, dict) else None
        for key in ("match_id", "home", "away")
    ]
    if None in ids or ids[1] == ids[2]:
        bad("subject", "needs match_id, home and away: the ids of the match and of its two teams")

    state = raw.get("state")
    if state not in STATES:
        bad("state", f"one of {', '.join(STATES)}")
    if raw.get("period") is not None and text(raw.get("period"), limit=40) is None:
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
        if any(v is not None and whole(v, maximum=MAX_GOALS) is None for v in (home, away)):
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
        match_id=ids[0],
        teams=(ids[1], ids[2]),
        state=state,
        period=raw.get("period") or "",
        clock=clock or {},
        final=final,
        home=home,
        away=away,
    ), {}


# --- The match -------------------------------------------------------------------------------


def _check_limits(token: LiveFeedToken, match: Match):
    if token.league_id is not None and match.stage.league_id != token.league_id:
        raise OutsideToken("this match is in another league than the token's")
    # The controller loads what is published; its match may have moved since.
    fields = (match.field_id, field_in_public(match))
    if token.field_id is not None and token.field_id not in fields:
        raise OutsideToken("this match is on another field than the token's")


def _teams(match: Match) -> tuple:
    return match.home_team_id, match.away_team_id


def _is_planned(match: Match, teams) -> bool:
    """The list has a change of teams only when it is published, and until then the controller
    goes on with the old ones."""
    return set(teams) in (set(public_teams(match)), set(_teams(match)))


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
    tz = tournament_tz(token.tournament)

    def side(team):
        return {"id": team.pk, "name": team.name}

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
    status: str  # applied | other_teams | duplicate | stale
    subject: str | None  # the match's code; None if a duplicate's match was deleted or unpublished
    final: str | None = None  # "staged", only for a final
    #: The match's result, if it has one, on the controller's sides.
    result: dict | None = None
    #: The teams in the live score, on the controller's sides, if an organizer set other ones.
    shown: dict | None = None


def _code(match: Match | None) -> str | None:
    return match.code if match is not None and match.is_published else None


def _result(match: Match, body: Body) -> dict | None:
    if match.status not in Match.REPORTED_STATUSES:
        return None
    goals = [match.home_goals, match.away_goals]
    if turned(body.teams, _teams(match)):
        goals.reverse()
    return {"home": goals[0], "away": goals[1]}


def _newer_elsewhere(token: LiveFeedToken, match: Match, body: Body) -> bool:
    """Another session's shown update was sent after this one (a restarted controller, or a
    second device on the same match). A session's row is its newest update, so the sessions'
    rows are enough."""
    return (
        ControllerUpdate.objects.filter(match=match, is_final=False)
        .exclude(status=ControllerUpdate.Status.STALE)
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
    for side in ("home", "away"):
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


def _marker(token: LiveFeedToken, body: Body) -> dict:
    return {"source": "live_feed", "live_feed": {"token": token.pk, "session": body.session}}


def _move_state(token: LiveFeedToken, match: Match, body: Body, heard, now) -> LiveState | None:
    """The update onto the match's live state, and what changed into the event log, unless a
    phone reports the match: then None. ``heard``: the teams that the controllers of this match
    sent before.

    Phones hold the tournament lock and controllers the match lock, so they do not exclude each
    other: PostgreSQL re-checks ``source`` after waiting on a phone's row, and the insert gives
    way to a phone's.
    """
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
        return row  # The controller was reset for its next match; the final may still wait.
    key = f"{CONTROLLER_KEY}{token.pk}"
    run = uuid.uuid5(uuid.NAMESPACE_OID, f"{key}/{body.session}")
    state = row or LiveState(
        source=LiveState.Source.CONTROLLER,
        running=False,
        home_team_id=match.home_team_id,
        away_team_id=match.away_team_id,
    )
    state.match = match
    if (state.key, state.run) != (key, run):
        state.key, state.run, state.lag = key, run, None  # another clock
        state.began_at = body.arrived
    if row is None or body.teams != heard:  # else an organizer's word may be newer
        # A team that stays keeps its side and its goals.
        if not set(body.teams).isdisjoint(state.teams):
            state.turned = turned(body.teams, state.teams)
        teams = body.teams[::-1] if state.turned else body.teams
        with audit_context(additional_data=_marker(token, body)):
            live_teams.set_teams(state, teams, actor=token.created_by)
    home, away = (body.away, body.home) if state.turned else (body.home, body.away)
    # A controller reports the score only when it has one; keep the last known one otherwise.
    score = {
        "home": before.home if home is None else home,
        "away": before.away if away is None else away,
    }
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
            return None
    if events:
        with audit_context(actor=token.created_by, additional_data=_marker(token, body)):
            live_events.log_events(events)
    live_push.push(match.pk)
    return state


def _is_repeat(row: ControllerUpdate | None, body: Body) -> bool:
    """Whether the session's last update was this final already. A controller that goes on
    sending its final state must not fill the organizers' list with it."""

    def decided(payload):
        shootout = (payload.get("detail") or {}).get("shootout")
        return payload["subject"], payload.get("score"), shootout

    return (
        row is not None
        and row.payload.get("final", False)
        and decided(row.payload) == decided(body.raw)
    )


def ingest(token: LiveFeedToken, body: Body) -> Outcome:
    """Keep ``body`` as its session's newest update and move the live state; a final also keeps
    its own row, staged. A replay of the session's newest is a duplicate; an older one is stale
    and not kept (a final is kept, stale).

    Raises ``NoMatch`` (404), ``OutsideToken`` or ``TokenFull`` (403).
    """
    try:
        return _ingest(token, body)
    except IntegrityError:
        # Another request stored the session's first row or this final in between. That is saved
        # now, so the second try sees it.
        return _ingest(token, body)


def _ingest(token: LiveFeedToken, body: Body) -> Outcome:
    with transaction.atomic():
        # ``no_key``: rows that refer to the match can be saved meanwhile.
        match = (
            Match.objects.published()
            .select_for_update(no_key=True, of=("self",))
            .select_related("stage__league")
            .filter(stage__league__tournament=token.tournament, pk=body.match_id)
            .first()
        )
        if match is None:
            raise NoMatch
        _check_limits(token, match)
        # By token: a token limited to one league cannot reach another token's sessions.
        updates = ControllerUpdate.objects.filter(token=token).select_related("match")
        if body.final:
            prior = updates.filter(event_id=body.event_id, is_final=True).first()
            if prior is not None:
                return Outcome("duplicate", _code(prior.match))
        session = updates.filter(session=body.session, is_final=False)
        row = session.select_for_update(of=("self",)).first()
        if row is not None and body.seq == row.seq:
            return Outcome("duplicate", _code(row.match))
        if not _is_planned(match, body.teams):
            teams = Team.objects.filter(league=match.stage.league_id, pk__in=body.teams)
            if teams.count() < 2:
                raise NoMatch
        stale = (row is not None and body.seq < row.seq) or _newer_elsewhere(token, match, body)
        now, played, state = timezone.now(), body.teams, None
        # With a result the pages show that. A controller that is reset for its next match must
        # not count the goals back.
        if not stale and match.status == Match.Status.SCHEDULED:
            last = (
                ControllerUpdate.objects.filter(match=match, is_final=False)
                .exclude(status=ControllerUpdate.Status.STALE)
                .first()
            )
            state = _move_state(token, match, body, last and last.sent_teams, now)
        if state is not None:
            played = state.teams[::-1] if state.turned else state.teams
        if stale:
            status = ControllerUpdate.Status.STALE
        elif _is_planned(match, played):
            status = ControllerUpdate.Status.APPLIED
        else:
            status = ControllerUpdate.Status.OTHER_TEAMS
        fields = {
            "tournament": token.tournament,
            "token": token,
            "session": body.session,
            "event_id": body.event_id,
            "source": body.source,
            "seq": body.seq,
            "sent_at": body.sent_at,
            "payload": body.raw,
            "match": match,
            "home_team_id": played[0],
            "away_team_id": played[1],
            "status": status,
        }
        is_repeat = body.final and _is_repeat(row, body)
        if (row is None or (body.final and not is_repeat)) and updates.count() >= MAX_ROWS:
            raise TokenFull
        if row is None:
            ControllerUpdate.objects.create(**fields)
        elif body.seq > row.seq:
            # Only a newer update replaces the row, so it stays the session's newest.
            session.filter(pk=row.pk).update(received_at=now, **fields)
        result = _result(match, body)
        shown = None if played == body.teams else {"home": played[0], "away": played[1]}
        if not body.final:
            return Outcome(status, match.code, result=result, shown=shown)
        if not is_repeat:
            ControllerUpdate.objects.create(
                is_final=True,
                final_state=ControllerUpdate.Final.STAGED,
                final_note=_staged_note(status),
                **fields,
            )
    # A final is never saved on arrival: the referee's confirmed submission wins over a feed
    # final, and a result the feed saved first would block it. A host confirms it instead.
    return Outcome(
        status, match.code, final=ControllerUpdate.Final.STAGED, result=result, shown=shown
    )


def dismiss(event: ControllerUpdate, *, host) -> None:
    ControllerUpdate.objects.filter(pk=event.pk).update(
        final_state=ControllerUpdate.Final.DISMISSED, handled_by=host, handled_at=timezone.now()
    )


def _staged_note(status: str) -> str:
    if status == ControllerUpdate.Status.OTHER_TEAMS:
        return OTHER_TEAMS
    if status == ControllerUpdate.Status.STALE:
        return "Older than the last update already shown."
    return "The referee's result comes first; save this one only if none arrives."


def _stage(event: ControllerUpdate, note: str):
    event.final_state, event.final_note = ControllerUpdate.Final.STAGED, note
    ControllerUpdate.objects.filter(pk=event.pk).update(
        final_state=event.final_state, final_note=note
    )


def final_choices(event: ControllerUpdate) -> list[tuple[bool, int, int]]:
    """``(turned, home, away)``: how the final's score can go to the teams the match has now. If
    both are new, nobody but the host knows which of them has which goals."""
    home, away = event.score.get("home"), event.score.get("away")
    if event.match is None or home is None or away is None:
        return []
    as_sent, other = (False, home, away), (True, away, home)
    if set(event.teams).isdisjoint(_teams(event.match)):
        return [as_sent, other]
    return [other if event.swapped else as_sent]


def confirm_final(event: ControllerUpdate, *, host, turned: bool | None = None) -> bool:
    """A host saves a staged final soccer score as the match result, unless one is there.
    ``turned`` is one of ``final_choices``; a match that has other teams now needs it.

    Only from SCHEDULED (``SCHEDULED_WITH_TEAMS`` in the CAS): a result the referee or anyone
    else entered is never overwritten; the final stays staged instead. The shoot-out goals in
    ``detail.shootout`` are not saved [pending: where shoot-out results go]. ``final_note`` says
    why it was not saved, or that the bracket after the match was not updated.
    Raises ``core.archive.TournamentArchived``.
    """
    match = Match.objects.select_related("stage__league__tournament").get(pk=event.match_id)
    if match.status != Match.Status.SCHEDULED:
        _stage(event, "The match already has a result; a person decides.")
        return False
    if match.home_team_id is None or match.away_team_id is None:
        _stage(event, "The match does not have both teams yet.")
        return False
    event.match = match
    choices = final_choices(event)
    if not choices:
        _stage(event, "The final update has no score.")
        return False
    if turned is None and set(event.teams) == set(_teams(match)):
        turned = event.swapped
    goals = next((goals for way, *goals in choices if way is turned), None)
    if goals is None:
        _stage(event, OTHER_TEAMS)
        return False
    home, away = goals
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


def finals_to_decide(tournament, now, wait) -> list[ControllerUpdate]:
    """The staged finals that need a person, the newest first. One counts only after ``wait``: the
    referee's own result often comes seconds later. Every final is staged, also when
    the referee sent the same score: one that its match already has as its result is left out,
    unless other teams played than planned."""
    waiting = staged_finals(
        tournament=tournament, match__isnull=False, received_at__lte=now - wait
    ).select_related(
        "match__stage", "match__home_team", "match__away_team", "home_team", "away_team"
    )
    return [event for event in waiting if not _is_saved(event)]


def _is_saved(event: ControllerUpdate) -> bool:
    match = event.match
    return (
        match.status == Match.Status.COMPLETED
        and _is_planned(match, event.teams)
        and (match.home_goals, match.away_goals) == (event.home_score, event.away_score)
    )


def ending_access(tournament, now) -> list[LiveFeedToken]:
    """The feed tokens in use that end before the tournament's last day is over, soonest first.
    One that another token replaces, valid to the end for the same matches or more, is left out."""
    tz = tournament_tz(tournament)
    end = datetime.datetime.combine(
        tournament.end_date + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz
    )
    if now >= end:
        return []
    tokens = list(
        LiveFeedToken.objects.filter(tournament=tournament, revoked_at__isnull=True).order_by(
            "expires_at", "pk"
        )
    )
    lasting = [t for t in tokens if t.expires_at >= end]

    def replaced(token):
        return any(
            t.league_id in (None, token.league_id) and t.field_id in (None, token.field_id)
            for t in lasting
        )

    return [t for t in tokens if t.last_used_at and t.expires_at < end and not replaced(t)]
