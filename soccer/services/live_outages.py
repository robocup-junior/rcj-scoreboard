"""Outages of live scores: recording them, and what the Live section shows about them.

A silence is written when the next update comes. One that never ended is not in the table: it is
worked out from the live state, so nothing has to watch the clock.
"""

from __future__ import annotations

import datetime
import hashlib
from collections import defaultdict
from operator import attrgetter
from typing import NamedTuple

from django.db.models import DurationField, ExpressionWrapper, F, Q

from soccer.models import LiveEvent, LiveFeedToken, LiveOutage, LiveState, Match
from soccer.models.live import CONTROLLER_KEY
from soccer.schedule.timing import effective_match_timing
from soccer.services.live_dropouts import silent_since
from soccer.services.live_push import FOLLOWED_FOR

PHONE, CONTROLLER = LiveState.Source.PHONE, LiveState.Source.CONTROLLER
_S = datetime.timedelta(seconds=1)
#: Phones send every 2 to 3 seconds and controllers every 10: what is shorter is normal.
GAP = {PHONE: 5 * _S, CONTROLLER: 15 * _S}
OUTAGE = {PHONE: 10 * _S, CONTROLLER: 30 * _S}
_NOT_PLAYED = (LiveState.Stage.PRE, LiveState.Stage.FULL_TIME)
_PLAY = frozenset(LiveState.Stage) - {*_NOT_PLAYED, LiveState.Stage.HALF_TIME}
#: Outages on this many fields that begin so close together are the server's or the network's.
_SAME_MOMENT, SAME_MOMENT_FIELDS = 10 * _S, 3
_NO_DURATION = datetime.timedelta(hours=1)


# --- Recording ----------------------------------------------------------------------------


def record(match, before: LiveState, now, *, key: str, again: bool = False) -> None:
    """``before``: the live state that an update of ``key`` is about to change. ``again``: the
    update starts the match anew instead of going on with it; then a silence longer than the
    match means that somebody had only tried it out."""
    if before.game_stage in _NOT_PLAYED:
        return
    began, ended = silent_since(before), now
    if (reported := _reported_at(match)) and reported < now:
        ended, key = reported, ""
    if again and ended - began > (match.duration or _NO_DURATION):
        return
    ended = min(ended, began + FOLLOWED_FOR)
    if ended - began >= GAP[before.source]:
        LiveOutage.objects.create(
            match=match,
            field_id=match.field_id,
            source=before.source,
            key=before.key,
            began_at=began,
            ended_at=ended,
            next_key=key,
        )


def _reported_at(match) -> datetime.datetime | None:
    """When the match was given its result; None while it is open, also after a reopening."""
    return match.reported_at if match.status in Match.REPORTED_STATUSES else None


# --- Reading ------------------------------------------------------------------------------


def outages(tournament, now, *, since=None, until=None) -> list[LiveOutage]:
    """The outages that began in this time, the newest first. ``still``: it goes on now."""
    length = ExpressionWrapper(F("ended_at") - F("began_at"), output_field=DurationField())
    long_enough = Q(source=PHONE, lasted__gte=OUTAGE[PHONE])
    long_enough |= Q(source=CONTROLLER, lasted__gte=OUTAGE[CONTROLLER])
    rows = _with_match(LiveOutage.objects.annotate(lasted=length).filter(long_enough))
    rows = rows.filter(match__stage__league__tournament=tournament)
    if since:
        rows = rows.filter(began_at__gte=since, began_at__lt=until)
    found = [*rows, *_unfinished(tournament, now, since, until)]
    return sorted(found, key=lambda row: row.began_at, reverse=True)


def gaps_of(match, now) -> list[LiveOutage]:
    """Every silence of one match, the short ones too, in the order in which they came."""
    rows = _with_match(LiveOutage.objects.filter(match=match))
    open_ones = [o for o in _unfinished(match.stage.league.tournament, now) if o.match == match]
    return sorted([*rows, *open_ones], key=lambda row: row.began_at)


def is_outage(row: LiveOutage) -> bool:
    return row.length >= OUTAGE[row.source]


def _with_match(rows):
    return rows.select_related("match__stage__league", "field")


def _unfinished(tournament, now, since=None, until=None) -> list[LiveOutage]:
    """After these no update came: the match was given a result, was left, or is silent now."""
    states = (
        LiveState.objects.filter(
            match__stage__league__tournament=tournament, last_seen__lt=now - OUTAGE[PHONE]
        )
        .exclude(game_stage__in=_NOT_PLAYED)
        .select_related("match__stage__league", "match__field")
    )
    if since:
        states = states.filter(last_seen__gte=since - FOLLOWED_FOR, last_seen__lt=until)
    found = []
    for state in states:
        match, began = state.match, silent_since(state)
        if since and not since <= began < until:  # a break may end on the next day
            continue
        ended, reported = min(now, began + FOLLOWED_FOR), _reported_at(match)
        if reported:
            ended = min(ended, reported)
        row = LiveOutage(
            match=match,
            field=match.field,
            source=state.source,
            key=state.key,
            began_at=began,
            ended_at=ended,
        )
        row.still = ended == now and not reported
        row.left = not reported and not row.still
        if is_outage(row):
            found.append(row)
    return found


def sender_names(tournament, keys) -> dict[str, str]:
    """A phone shows as four characters of its key, never with a person's name."""
    tokens = {
        f"{CONTROLLER_KEY}{pk}": label
        for pk, label in LiveFeedToken.objects.filter(tournament=tournament).values_list(
            "pk", "label"
        )
    }
    return {
        key: f"Controller {tokens.get(key, '')}".strip()
        if key.startswith(CONTROLLER_KEY)
        else f"Phone {hashlib.sha256(key.encode()).hexdigest()[:4].upper()}"
        for key in set(keys)
    }


def same_moment(rows) -> list[list[LiveOutage]]:
    """Outages that began at the same moment on several fields: not one phone's fault."""
    groups, group = [], []
    for row in sorted(rows, key=lambda row: row.began_at):
        if group and row.began_at - group[0].began_at > _SAME_MOMENT:
            groups.append(group)
            group = []
        group.append(row)
    groups.append(group)
    return [g for g in groups if len({row.field_id for row in g}) >= SAME_MOMENT_FIELDS]


# --- The playing time ------------------------------------------------------------------------


def played(tournament, now, *, since=None, until=None) -> dict[Match, list[tuple]]:
    """Each match with a live score and when it was played, as ``(start, end, key)`` per half and
    sender. Breaks are left out. How long a match went on after its last update is not known: the
    length of its halves and break counts, or it would look better the earlier its phone failed."""
    states = LiveState.objects.filter(match__stage__league__tournament=tournament)
    if since:
        # ``began_at`` moves when another phone takes over, also after midnight.
        next_day = until + datetime.timedelta(days=1)
        states = states.filter(began_at__gte=since, began_at__lt=next_day)
    timing = "match__stage__league__tournament__schedule_template"
    override = "match__stage__league__schedule_overrides"
    states = {s.match_id: s for s in states.select_related("match__field", timing, override)}
    turns = defaultdict(list)
    for event in LiveEvent.objects.filter(
        match__in=states, type__in=("clock_start", "stage_change", "takeover", "match_end")
    ).only("match_id", "key", "run", "type", "game_stage", "at", "lag", "received_at"):
        turn = _Turn(event.server_at, (event.key, event.run), event.type, event.game_stage in _PLAY)
        turns[event.match_id].append(turn)
    found = {}
    for pk, state in states.items():
        parts = _parts(turns[pk], state, now)
        if since:
            parts = [part for part in parts if since <= part[0] < until]
        if parts:
            found[state.match] = parts
    return found


class _Turn(NamedTuple):
    at: datetime.datetime
    run: tuple
    type: str
    playing: bool | None


def _parts(turns, state, now) -> list[tuple]:
    timing = effective_match_timing(state.match)
    planned = timing.play_duration + timing.half_time_duration
    # A controller that replaces another one, or starts again, need not send an event.
    turns.append(_Turn(state.began_at, (state.key, state.run), "", None))
    parts, start, sender, gone = [], None, None, set()
    for turn in sorted(turns, key=attrgetter("at")):
        if turn.run in gone:  # a replaced phone that went on without a connection
            continue
        playing = start is not None if turn.playing is None else turn.playing
        if start and (not playing or turn.run != sender):
            parts.append((start, turn.at, sender[0]))
            start = None
        if parts and turn.run != sender and turn.type != "takeover":
            last_start, last_end, _key = parts[-1]
            if turn.at - min(last_end, last_start + planned) > planned:
                parts.clear()  # somebody had only tried it out
        if turn.run != sender:
            if sender and not sender[0].startswith(CONTROLLER_KEY):
                gone.add(sender)
            sender = turn.run
        if playing and start is None:
            start = turn.at
    if start:
        first = parts[0][0] if parts else start
        ended = min(max(state.last_seen, first + planned), _reported_at(state.match) or now, now)
        parts.append((start, ended, sender[0]))
    # A match that was reopened hours later was not played all the time.
    return [(a, min(b, a + planned), key) for a, b, key in parts if b > a]


def reliability(matches, rows) -> tuple[dict, dict]:
    """Per field and per sender: ``played``, ``silent``, the number of ``outages`` and ``where``.
    A silence belongs to whoever should have sent then."""
    fields, senders = defaultdict(_Share), defaultdict(_Share)
    by_match = defaultdict(list)
    for row in rows:
        by_match[row.match_id].append(row)
    for match, parts in matches.items():
        for start, end, key in parts:
            silent = sum(
                (
                    max(_S * 0, min(row.ended_at, end) - max(row.began_at, start))
                    for row in by_match[match.pk]
                ),
                _S * 0,
            )
            for share in (fields[match.field], senders[key]):
                share.played += end - start
                share.silent += silent
                share.where.add(match.field.name if match.field else "No field")
    for match in matches:
        for row in by_match[match.pk]:
            fields[match.field].outages += 1
            if row.key in senders:
                senders[row.key].outages += 1
    return dict(fields), dict(senders)


class _Share:
    def __init__(self):
        self.played = self.silent = _S * 0
        self.outages, self.where = 0, set()

    @property
    def percent(self) -> float:
        """Rounded down: 100 means that nothing was missing."""
        if not self.played:
            return 0.0
        return int(1000 * max(0, 1 - self.silent / self.played)) / 10
