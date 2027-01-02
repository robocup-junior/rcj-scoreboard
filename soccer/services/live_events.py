"""Live events from the referee app: check them, log them and keep the match's live state.

A live event never changes a match result. One that arrives after the result and disagrees with
it becomes a to-do (``result_mismatches``), and so does a goal of a phone that another one
replaced (``late_goals``).
"""

from __future__ import annotations

import base64
import binascii
import datetime
import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby
from operator import attrgetter

from auditlog.models import LogEntry
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.db import transaction
from django.db.models import Exists, F, Min, OuterRef, Q, Subquery
from django.utils import timezone

from core.activity.audit import log_bulk
from soccer.models import KeptResult, LiveEvent, LiveState, Match
from soccer.models.live import CONTROLLER_KEY
from soccer.services.match_writes import parse_device_time

VERSION = 1
BATCH = "events"  # the ``type`` of a batch
MAX_EVENTS = 100
#: Events kept for one match, whatever link they come with. A match with a goal a minute, in
#: which every robot leaves the field each minute, has about 250.
MAX_PER_MATCH = 1000
MAX_BODY_BYTES = 512 * 1024
MAX_PAYLOAD_CHARS = 4096

_MAX_MS = 24 * 60 * 60 * 1000
_MAX_SCORE = 999
_MAX_SEQ = 2**31 - 1
_MAX_ROBOTS = 10
#: A send time further back than this is a corrected phone clock, not a batch out of order.
_REORDER_WINDOW = datetime.timedelta(minutes=1)
_CLOCK = ("game_stage", "game_ms", "remaining_ms", "running")
_MS = datetime.timedelta(milliseconds=1)
#: How late a second may tick on a phone.
_SLACK_MS = 50
#: Delivery times never differ this much: the phone's clock was set.
_CLOCK_WAS_SET = datetime.timedelta(seconds=5)
#: The two clocks may drift apart, so the quickest delivery counts less with time.
_LAG_GROWS = 0.001
#: Two goals of one team this close together may be one goal counted twice.
DOUBLE_GOAL_WINDOW = datetime.timedelta(seconds=5)
#: What the audit log says about them. ``key`` is the phone or controller.
_LOGGED_FIELDS = ("type", "home", "away", "game_stage", "game_ms", "at", "key", "data")
_STAGES = frozenset(
    {
        LiveEvent.Stage.FIRST_HALF,
        LiveEvent.Stage.HALF_TIME,
        LiveEvent.Stage.SECOND_HALF,
        LiveEvent.Stage.FULL_TIME,
    }
)
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


class _Invalid(Exception):
    """A field that breaks the format; ``args[0]`` names it."""


@dataclass
class Batch:
    key: str
    sent_at: datetime.datetime
    clock: dict | None
    events: list


@dataclass
class _Checked:
    """One event of a batch: ``event`` is unsaved, or None with the ``reason`` it is refused."""

    id: str | None
    event: LiveEvent | None = None
    reason: str = ""


# --- Reading the format -----------------------------------------------------------------


def _int(raw, name, low, high):
    value = raw.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _Invalid(name)
    return value


def _bool(raw, name):
    if not isinstance(raw.get(name), bool):
        raise _Invalid(name)
    return raw[name]


def _choice(raw, name, choices):
    value = raw.get(name)
    if not isinstance(value, str) or value not in choices:
        raise _Invalid(name)
    return value


def _uuid(raw, name):
    value = raw.get(name)
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise _Invalid(name)
    return uuid.UUID(value)


def _time(raw, name):
    value = parse_device_time(raw.get(name))
    if value is None:
        raise _Invalid(name)
    return value


def _decode(raw, size):
    """``size`` bytes from unpadded base64url, or None."""
    if not isinstance(raw, str) or not _BASE64URL.fullmatch(raw):
        return None
    try:
        value = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except binascii.Error, ValueError:
        return None
    # The re-encoding refuses a second spelling of the same bytes: ``key`` is an identity.
    if len(value) != size or base64.urlsafe_b64encode(value).decode().rstrip("=") != raw:
        return None
    return value


def _reading(raw):
    return {
        "run": _uuid(raw, "run"),
        "game_stage": _choice(raw, "stage", _STAGES),
        "game_ms": _int(raw, "game_ms", 0, _MAX_MS),
        "remaining_ms": _int(raw, "remaining_ms", 0, _MAX_MS),
        "running": _bool(raw, "running"),
        "home": _int(raw, "home", 0, _MAX_SCORE),
        "away": _int(raw, "away", 0, _MAX_SCORE),
    }


def _side(raw):
    return _choice(raw, "side", {"home", "away"})


def _goal_removed(raw):
    goal_id = None if raw.get("goal_id") is None else str(_uuid(raw, "goal_id"))
    return {"side": _side(raw), "goal_id": goal_id}


def _goals_confirmed(raw):
    ids = raw.get("goal_ids")
    if not isinstance(ids, list) or len(ids) != 2:
        raise _Invalid("goal_ids")
    return {"goal_ids": [str(_uuid({"goal_ids": value}, "goal_ids")) for value in ids]}


def _robot(raw):
    return {"side": _side(raw), "robot": _int(raw, "robot", 1, 5)}


def _robot_out(raw):
    data = _robot(raw)
    if raw.get("penalty_ms") is not None:
        data["penalty_ms"] = _int(raw, "penalty_ms", 0, _MAX_MS)
    return data


def _takeover(raw):
    """Another phone goes on with the match: the run it continues and the robots off the field."""
    key, robots = raw.get("from_key"), raw.get("robots_out")
    if _decode(key, 32) is None:
        raise _Invalid("from_key")
    if (
        not isinstance(robots, list)
        or len(robots) > _MAX_ROBOTS
        or not all(isinstance(robot, dict) for robot in robots)
    ):
        raise _Invalid("robots_out")
    return {
        "from_key": key,
        "from_run": str(_uuid(raw, "from_run")),
        "from_seq": _int(raw, "from_seq", 1, _MAX_SEQ),
        "robots_out": [
            _off_field(_robot_out(robot), _int(robot, "game_ms", 0, _MAX_MS)) for robot in robots
        ],
    }


def _off_field(data, game_ms):
    """A robot off the field as ``live`` and a takeover list it."""
    return {
        "side": data["side"],
        "robot": data["robot"],
        "game_ms": game_ms,
        "penalty_ms": data.get("penalty_ms"),
    }


#: Each event type and its ``data``, reduced to the fields the format names.
_DATA = {
    "clock_start": lambda raw: {},
    "clock_stop": lambda raw: {},
    "clock_set": lambda raw: {
        "from_game_ms": _int(raw, "from_game_ms", 0, _MAX_MS),
        "from_remaining_ms": _int(raw, "from_remaining_ms", 0, _MAX_MS),
    },
    "stage_change": lambda raw: {"from": _choice(raw, "from", _STAGES)},
    "goal": lambda raw: {"side": _side(raw), "automatic": _bool(raw, "automatic")},
    "goal_removed": _goal_removed,
    "goals_confirmed": _goals_confirmed,
    "robot_out": _robot_out,
    "robot_in": _robot,
    "takeover": _takeover,
    "match_end": lambda raw: {"reason": _choice(raw, "reason", {"time", "ended_early"})},
}


def parse_batch(body) -> tuple[Batch | None, dict]:
    """``(batch, errors)``; the events themselves are checked one by one later."""
    errors = {}
    if body.get("type") != BATCH:
        errors["type"] = [f"must be '{BATCH}'"]
    key = body.get("key")
    if _decode(key, 32) is None:
        errors["key"] = ["must be a base64url Ed25519 public key"]
    sent_at = parse_device_time(body.get("sent_at"))
    if sent_at is None:
        errors["sent_at"] = ["must be a time with its UTC offset"]
    events = body.get("events")
    if not isinstance(events, list):
        errors["events"] = ["must be a list"]
    clock = body.get("clock")
    if clock is not None:
        try:
            if not isinstance(clock, dict):
                raise _Invalid("clock")
            clock = _reading(clock)
        except _Invalid as exc:
            errors["clock"] = [f"invalid {exc}"]
    if errors:
        return None, errors
    return Batch(key=key, sent_at=sent_at, clock=clock, events=events), errors


def _load_payload(text):
    """The payload as a dict; empty when it is not a JSON object."""
    try:
        payload = json.loads(text)
    except ValueError, RecursionError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _signed(payload, text, signature):
    key, sig = _decode(payload.get("key"), 32), _decode(signature, 64)
    if key is None or sig is None:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(sig, text.encode("utf-8"))
    except InvalidSignature, ValueError:  # ValueError: text with a lone surrogate
        return False
    return True


def _check(raw, match) -> _Checked:
    """One event against the signature, the format and the match, in that order."""
    text = raw.get("payload") if isinstance(raw, dict) else None
    if not isinstance(text, str) or len(text) > MAX_PAYLOAD_CHARS:
        return _Checked(None, reason="bad_event")
    payload = _load_payload(text)
    try:
        event_id = _uuid(payload, "id")
    except _Invalid:
        return _Checked(None, reason="bad_event")
    # Echoed as sent: the phone looks its event up by this text.
    sent_id = payload["id"]
    if not _signed(payload, text, raw.get("sig")):
        return _Checked(sent_id, reason="bad_signature")
    try:
        _int(payload, "v", VERSION, VERSION)
        event_type = _choice(payload, "type", _DATA)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise _Invalid("data")
        event = LiveEvent(
            match=match,
            event_id=event_id,
            key=payload["key"],
            seq=_int(payload, "seq", 1, _MAX_SEQ),
            type=event_type,
            at=_time(payload, "at"),
            data=_DATA[event_type](data),
            payload=text,
            signature=raw["sig"],
            **_reading(payload),
        )
    except _Invalid:
        return _Checked(sent_id, reason="bad_event")
    if payload.get("match_code") != match.code:
        return _Checked(sent_id, reason="wrong_match")
    return _Checked(sent_id, event=event)


def check_events(batch, match) -> list[_Checked]:
    """The batch's events, checked. Reads nothing, so it runs before any lock is taken."""
    return [_check(raw, match) for raw in batch.events]


# --- Storing ----------------------------------------------------------------------------


def store_events(match, batch, checked, now) -> list[dict]:
    """Log the new events and move the live state; one result per event, in order.

    The caller holds the tournament row lock, which also serialises the batches of a match:
    two of them cannot both count the same free places. Past ``MAX_PER_MATCH`` a new event is
    refused for good, and a repeat of a kept one is still answered as a duplicate.
    """
    ids = [item.event.event_id for item in checked if item.event]
    known = dict(
        LiveEvent.objects.filter(match=match, event_id__in=ids).values_list("event_id", "payload")
    )
    room = MAX_PER_MATCH - LiveEvent.objects.filter(match=match).count()
    # Read under the lock: a result saved while this batch waited for it came first.
    received_at = timezone.now()
    fresh, results = [], []
    for item in checked:
        if item.event is None:
            results.append({"id": item.id, "status": "rejected", "reason": item.reason})
        elif item.event.event_id not in known:
            if len(fresh) >= room:
                results.append({"id": item.id, "status": "rejected", "reason": "match_full"})
                continue
            known[item.event.event_id] = item.event.payload
            item.event.received_at, item.event.lag = received_at, now - batch.sent_at
            fresh.append(item.event)
            results.append({"id": item.id, "status": "accepted"})
        elif known[item.event.event_id] == item.event.payload:
            results.append({"id": item.id, "status": "duplicate"})
        else:
            results.append({"id": item.id, "status": "rejected", "reason": "id_reused"})
    if fresh:
        _follow(match, batch, fresh, now)
        log_events(fresh)
    return results


def log_events(events):
    """Save the events, in the audit log too."""
    LiveEvent.objects.bulk_create(events)
    log_bulk(events, action=LogEntry.Action.CREATE, changes_for=_logged_changes)


def _logged_changes(event):
    values = {name: getattr(event, name) for name in _LOGGED_FIELDS}
    values.update(at=event.at.isoformat(), data=json.dumps(event.data))
    return {name: ["None", str(value)] for name, value in values.items()}


def _follow(match, batch, fresh, now):
    """Move the live state to the newest event of the run it follows. A new run takes over, but
    not one that began earlier: its phone was offline while another one started."""
    # Locked: heartbeats write to it without the tournament lock.
    states = LiveState.objects.select_for_update().filter(match=match)
    state = states.first()
    if state is None:
        # A controller may be adding the row now; it holds the match's lock while it does.
        Match.objects.select_for_update(no_key=True).filter(pk=match.pk).exists()
        state = states.first()
    seen = set(LiveEvent.objects.filter(match=match).values_list("key", "run").distinct())
    newest = None
    for event in fresh:
        run = (event.key, event.run)
        if run not in seen:
            seen.add(run)
            if (
                state is None
                or state.source == LiveState.Source.CONTROLLER
                or event.server_at >= state.began_at
            ):
                # A new start loads the planned teams, a takeover goes on with those that play.
                goes_on = state is not None and event.type == "takeover"
                home, away = state.teams if goes_on else (match.home_team_id, match.away_team_id)
                state = LiveState(
                    pk=state.pk if state else None,
                    match=match,
                    key=event.key,
                    run=event.run,
                    seq=0,
                    began_at=event.server_at,
                    home_team_id=home,
                    away_team_id=away,
                    follows_plan=goes_on and state.follows_plan,
                )
        if run != (state.key, state.run) or event.seq <= state.seq:
            continue
        state.seq = event.seq
        newest = event
        # A heartbeat sent after this batch may have arrived first; its clock and times stay.
        overtaken = (
            state.sent_at is not None
            and batch.sent_at < state.sent_at <= batch.sent_at + _REORDER_WINDOW
        )
        if not overtaken:
            reading = {name: getattr(event, name) for name in _CLOCK}
            set_clock(state, reading, at=event.at, sent_at=batch.sent_at, now=now)
    if newest is None:
        return
    state.home, state.away = newest.home, newest.away
    state.save()


def _same_length(state, game_ms, remaining_ms) -> bool:
    """Whether the time played and the time left still add up: else one of them was corrected."""
    if not game_ms or remaining_ms is None:
        return True  # one of them is not sent
    return abs(state.game_ms + state.remaining_ms - game_ms - remaining_ms) < 1000


def set_clock(state, reading, *, at, sent_at, now):
    """Move ``state`` to the clock its sender read at ``at``, by the sender's own clock.

    ``state.lag`` is the server's clock minus the sender's, by the quickest delivery so far: a
    slow one does not move the game time. A reading in whole seconds is up to a second behind.
    It only corrects a running clock that it contradicts, because that one counts from the exact
    time of its start.
    """
    lag = now - sent_at
    if state.lag is not None:
        known = state.lag + (now - state.last_seen) * _LAG_GROWS
        if abs(lag - known) < _CLOCK_WAS_SET:
            lag = min(lag, known)
            state.as_of += lag - state.lag
    state.lag, state.sent_at, state.last_seen = lag, sent_at, now
    as_of = min(at + lag, now)
    game_ms, remaining_ms = reading["game_ms"], reading["remaining_ms"]
    if (
        state.running
        and reading["running"]
        and state.game_stage == reading["game_stage"]
        and (state.remaining_ms is None) == (remaining_ms is None)
        and _same_length(state, game_ms, remaining_ms)
    ):
        # Not every controller sends both (MSL only the time played).
        shown = game_ms if remaining_ms is None else -remaining_ms
        counted = state.game_ms if remaining_ms is None else -state.remaining_ms
        ahead = counted + (as_of - state.as_of) / _MS - shown
        rounded = 999 if shown % 1000 == 0 else 0
        if -_SLACK_MS <= ahead <= rounded + _SLACK_MS:
            return
        if 0 < ahead < 2 * rounded:
            game_ms += rounded
            remaining_ms = remaining_ms and max(0, remaining_ms - rounded)
    state.game_stage, state.running = reading["game_stage"], reading["running"]
    state.game_ms, state.remaining_ms, state.as_of = game_ms, remaining_ms, as_of


def apply_clock(match, batch, now) -> bool:
    """The batch's clock onto the live state, when it belongs to the run the state follows.
    Returns whether it did.

    Its score is left out: the clock is unsigned, and a score only changes with a signed event.
    """
    if batch.clock is None:
        return False
    in_order = Q(sent_at__lte=batch.sent_at) | Q(sent_at__gt=batch.sent_at + _REORDER_WINDOW)
    with transaction.atomic():
        followed = LiveState.objects.select_for_update().filter(
            in_order, match=match, key=batch.key, run=batch.clock["run"]
        )
        state = followed.first()
        if state is None:
            return False
        set_clock(state, batch.clock, at=batch.sent_at, sent_at=batch.sent_at, now=now)
        state.save(update_fields=[*_CLOCK, "as_of", "lag", "sent_at", "last_seen"])
    return True


# --- Going on with a match on another phone ---------------------------------------------


def resume_state(match, now) -> dict | None:
    """What a second phone needs to go on with ``match``, or None: no phone seen, or it is over.

    Times are ages on the server's clock, so the phone's own clock does not matter.
    """
    state = LiveState.objects.filter(match=match, source=LiveState.Source.PHONE).first()
    if state is None or match.status != Match.Status.SCHEDULED:
        return None
    # The clock when the phone was last heard, in the whole seconds of the format.
    passed = 0
    if state.running:
        passed = min(max(0, (state.last_seen - state.as_of) // _MS), state.remaining_ms)
        passed -= (passed - state.remaining_ms) % 1000
    in_half = state.game_stage != LiveState.Stage.HALF_TIME
    return {
        "key": state.key,
        "run": str(state.run),
        "seq": state.seq,
        "stage": state.game_stage,
        "game_ms": state.game_ms + (passed if in_half else 0),
        "remaining_ms": state.remaining_ms - passed,
        "running": state.running,
        "home": state.home,
        "away": state.away,
        "age_ms": _age_ms(state.as_of + passed * _MS, now),
        "last_seen_ms": _age_ms(state.last_seen, now),
        "robots_out": _robots_out(state),
    }


def _age_ms(moment, now):
    return max(0, (now - moment) // datetime.timedelta(milliseconds=1))


def _robots_out(state):
    if state.game_stage == LiveState.Stage.FULL_TIME:
        return []
    events = LiveEvent.objects.filter(
        match=state.match_id,
        key=state.key,
        run=state.run,
        type__in=("takeover", "robot_out", "robot_in"),
    ).order_by("seq")
    out = {}
    for event_type, data, game_ms in events.values_list("type", "data", "game_ms"):
        if event_type == "takeover":
            out = {(robot["side"], robot["robot"]): robot for robot in data["robots_out"]}
        elif event_type == "robot_out":
            out[data["side"], data["robot"]] = _off_field(data, game_ms)
        else:
            out.pop((data["side"], data["robot"]), None)
    return list(out.values())


def continued_runs(**events) -> dict[tuple, int]:
    """The runs that the followed run of a match goes on with, through every takeover, newest
    first: ``{(match, key, run): seq}``. ``seq`` is the last event the next phone knew about.

    ``events`` filters the takeovers, such as by ``match``.
    """
    before = {
        (match, key, run): (match, data["from_key"], uuid.UUID(data["from_run"]), data["from_seq"])
        for match, key, run, data in LiveEvent.objects.filter(
            type="takeover", **events
        ).values_list("match", "key", "run", "data")
    }
    known = {}
    if before:
        matches = {match for match, _, _ in before}
        followed = LiveState.objects.filter(match__in=matches).values_list("match", "key", "run")
        for run in followed:
            # Popped, so runs that name each other end the walk.
            while step := before.pop(run, None):
                *run, seq = step
                run = tuple(run)
                known[run] = seq
    return known


def replaced_runs(**events) -> dict[tuple, int]:
    """``continued_runs``, and before them the runs of other phones with a goal that came only
    after the followed run had begun: the referee started again without it. On the same phone,
    the referee saw that goal and still started again."""
    known = continued_runs(**events)
    missed = (
        LiveEvent.objects.filter(
            ~Q(key=F("match__live_state__key")),
            received_at__gt=F("match__live_state__began_at"),
            type__in=("goal", "goal_removed"),
            **events,
        )
        .exclude(key__startswith=CONTROLLER_KEY)
        .values_list("match", "key", "run")
        .annotate(first=Min("seq"))
        .order_by("first")
    )
    for *run, first in missed:
        known.setdefault(tuple(run), first - 1)
    return known


def of_runs(runs) -> Q:
    """The events of these ``(match, key, run)``; for no runs it filters nothing."""
    found = Q()
    for match, key, run in runs:
        found |= Q(match=match, key=key, run=run)
    return found


# --- The to-do --------------------------------------------------------------------------


#: For ``live_timeline.goal_text``.
_WHO_PLAYS = ("home_team", "away_team", "live_state__home_team", "live_state__away_team")


def result_mismatches(tournament) -> list[Match]:
    """Completed matches whose last event came after the result and has another score.

    Each match carries that score as ``live_home`` and ``live_away``. Correcting the result
    records it anew, so the events count as seen and the match leaves the list. So does a score
    that the referee also sent as the result: the committee is asked about that one
    (``soccer.services.kept_results``), or has decided to keep the saved one.
    """
    last = LiveEvent.objects.filter(
        match=OuterRef("pk"), key=OuterRef("live_state__key"), run=OuterRef("live_state__run")
    ).order_by("-seq")
    return list(
        Match.objects.filter(stage__league__tournament=tournament, status=Match.Status.COMPLETED)
        .annotate(
            live_home=Subquery(last.values("home")[:1]),
            live_away=Subquery(last.values("away")[:1]),
            live_received=Subquery(last.values("received_at")[:1]),
        )
        .filter(live_received__gt=F("reported_at"))
        .exclude(live_home=F("home_goals"), live_away=F("away_goals"))
        .exclude(
            Exists(
                KeptResult.objects.filter(
                    Q(state=KeptResult.State.WAITING)
                    | Q(
                        state=KeptResult.State.SET_ASIDE,
                        decided_at__gte=OuterRef("reported_at"),
                    ),
                    match=OuterRef("pk"),
                    home_goals=OuterRef("live_home"),
                    away_goals=OuterRef("live_away"),
                )
            )
        )
        .select_related("stage")
        .order_by("number", "pk")
    )


def late_goals(tournament) -> list[Match]:
    """Matches with a goal that a phone sent after another one had gone on without it.

    Each match carries these goals, and removed goals, as ``late_goals``, the newest arrival last.
    The server cannot know whether the referee added them on the other phone. A later result that
    differs from that phone's score was decided by somebody, so the match leaves the list.
    """
    known = replaced_runs(match__stage__league__tournament=tournament)
    if not known:
        return []
    late = defaultdict(list)
    events = LiveEvent.objects.filter(of_runs(known), type__in=("goal", "goal_removed"))
    for event in events.defer("payload", "signature").order_by("pk"):
        if event.seq > known[event.match_id, event.key, event.run]:
            late[event.match_id].append(event)
    matches = (
        Match.objects.filter(
            status__in=(Match.Status.SCHEDULED, Match.Status.COMPLETED), pk__in=late
        )
        .select_related("stage", *_WHO_PLAYS)
        .order_by("number", "pk")
    )
    found = []
    for match in matches:
        goals, live = _without_undone(late[match.pk]), match.live_state
        if match.status == Match.Status.COMPLETED and (match.home_goals, match.away_goals) != (
            live.home,
            live.away,
        ):
            goals = [goal for goal in goals if goal.received_at > match.reported_at]
        match.late_goals = goals
        if match.late_goals:
            found.append(match)
    return found


def _without_undone(events):
    """A goal and its own removal cancel each other out."""
    undone = {str(e.event_id) for e in events if e.type == "goal"} & {
        e.data["goal_id"] for e in events if e.type == "goal_removed"
    }
    return [e for e in events if undone.isdisjoint({str(e.event_id), e.data.get("goal_id")})]


def possible_double_goals(tournament) -> list[tuple[LiveEvent, LiveEvent]]:
    """Two goals of one team within ``DOUBLE_GOAL_WINDOW``, ``(earlier, later)``.

    Both keep counting. A pair leaves the list when the referee removes one of the goals or
    confirms both. Automatic goals and runs that were played again are left out; a run that
    another phone went on with still counts.
    """
    followed = Q(key=F("match__live_state__key"), run=F("match__live_state__run"))
    current = LiveEvent.objects.filter(
        followed | of_runs(continued_runs(match__stage__league__tournament=tournament)),
        match__stage__league__tournament=tournament,
    )
    close = LiveEvent.objects.filter(
        match=OuterRef("match"),
        key=OuterRef("key"),
        run=OuterRef("run"),
        type="goal",
        seq__lt=OuterRef("seq"),
        at__gte=OuterRef("at") - DOUBLE_GOAL_WINDOW,
    )
    events = (
        current.filter(
            type__in=("goal", "goal_removed", "goals_confirmed"),
            match__in=current.filter(Exists(close), type="goal").values("match"),
        )
        .select_related("match__stage", *(f"match__{name}" for name in _WHO_PLAYS))
        .defer("payload", "signature")
        .order_by("match__number", "match_id", "key", "run", "seq")
    )
    return [
        pair
        for _, group in groupby(events, attrgetter("match_id", "key", "run"))
        for pair in _pairs(list(group))
    ]


def _pairs(events):
    removed = {e.data["goal_id"] for e in events if e.type == "goal_removed"}
    confirmed = {frozenset(e.data["goal_ids"]) for e in events if e.type == "goals_confirmed"}
    previous = {}
    for goal in events:
        if goal.type != "goal" or goal.data["automatic"] or str(goal.event_id) in removed:
            continue
        if goal.from_controller:  # no referee tapped it twice
            continue
        first = previous.get(goal.data["side"])
        previous[goal.data["side"]] = goal
        if (
            first is not None
            and abs(goal.at - first.at) <= DOUBLE_GOAL_WINDOW
            and frozenset((str(first.event_id), str(goal.event_id))) not in confirmed
        ):
            yield first, goal
