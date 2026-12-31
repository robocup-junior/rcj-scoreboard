"""Ripple preview for shifts of one or many matches (#388 B6).

A shift of the selected matches by a delta gives new spans. Every collision with a match that
is not moving (field, team, rest, referee, blocked period, outside a window) is listed. The host
adds the colliding match to the shift ("shift these too", repeated until nothing new is pulled
in) or leaves the collision flagged: the shift then applies with those problems accepted and
they show in the schedule scan (``schedule_problems``).

The preview is read-only. What it found is signed into a token that carries the version of every
moved match and of every match a flagged collision points at; applying it refuses if any of them
changed in between.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass, field

from django.core import signing

from core.calendar.busy import holding_matches
from soccer.models import Match
from soccer.schedule import problems as kinds
from soccer.schedule import warnings as registry
from soccer.schedule.changes import (
    ScheduleChange,
    ScheduleChangeError,
    _fresh_changes,
    short_notice,
    short_notice_minutes,
)
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.slot_checks import (
    _block_label,
    blocked_overlaps,
    off_grid_label,
    placement_problems,
    rest_shortfalls,
    soft_blocked_overlaps,
    team_event_overlaps,
)
from soccer.schedule.timing import effective_match_duration, rest_gap

TOKEN_SALT = "soccer.ripple"
#: "Apply anyway" applies the held plan only while it is this fresh (SSC-071).
TOKEN_MAX_AGE = 10 * 60
EXPIRED_NOTE = "The plan you confirmed is more than 10 minutes old. Check it again."
CHANGED_NOTE = "The shift changed since you confirmed it. Check it again."
MAX_ROUNDS = 100
OFF_GRID = registry.OFF_GRID
#: Without another match in the way, these say their whole sentence: a referee's names them.
_SENTENCE_KINDS = frozenset(
    {registry.REFEREE_HOURS, registry.REFEREE_OVERLAP, registry.OUTSIDE_TOURNAMENT_DATES}
)


@dataclass(frozen=True)
class Collision:
    match: Match  # a moved match
    kind: str
    message: str
    other: Match | None = None  # the match that is not moving, when there is one

    @property
    def warning(self) -> bool:
        """Amber, not red: events and soft blocks warn the way the schedule scan does."""
        return self.kind in kinds.WARNING_KINDS


class PreviewExpired(ScheduleChangeError):
    """The held plan is older than ``TOKEN_MAX_AGE``."""


@dataclass(frozen=True)
class Move:
    match: Match
    old_start: datetime.datetime
    new_start: datetime.datetime


@dataclass
class Ripple:
    moves: list[Move] = field(default_factory=list)
    collisions: list[Collision] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    token: str = ""

    @property
    def has_off_grid(self) -> bool:
        return any(c.kind == OFF_GRID for c in self.collisions)

    @property
    def level(self) -> str | None:
        """``red`` if a team would play twice at once, ``amber`` for other warnings, else None."""
        return registry.level_of(c.kind for c in self.collisions)

    @property
    def pullable(self) -> list[Match]:
        """Matches a collision points at that could be added to the shift, once each."""
        seen = {}
        for collision in self.collisions:
            other = collision.other
            if other is not None and other.pk not in seen and movable(other):
                seen[other.pk] = other
        return list(seen.values())


def shiftable(match) -> bool:
    """A match the host may select for a shift: one still to play or, with the red confirmation,
    a played one (W-3). It needs a kickoff and a table to shift from."""
    return (
        match.is_reschedulable and match.scheduled_start is not None and match.field_id is not None
    )


def movable(match) -> bool:
    """A match a shift may pull along when it is in the way: only one still to play. A played
    match is never moved just because a shift lands on it; the host adds it by hand."""
    return (
        match.status == Match.Status.SCHEDULED
        and not match.is_bye
        and match.scheduled_start is not None
        and match.field_id is not None
    )


def _overlap(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def _others(tournament, moving):
    return list(
        holding_matches(
            Match.objects.filter(
                stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
            )
        )
        .exclude(pk__in=moving)
        .select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        .prefetch_related("match_referees")
        .order_by("pk")
    )


def _colliders(placement, others):
    """``(kind, other)`` pairs: the matches that are not moving and clash with the new slot."""
    match = placement.match
    start = placement.start
    end = start + effective_match_duration(match)
    gap = rest_gap(match.stage.league)
    teams = {match.home_team_id, match.away_team_id} - {None}
    refs = {ref.pk for ref, _ in placement.assignments}
    found = []
    for other in others:
        o_start = other.scheduled_start
        o_end = o_start + effective_match_duration(other)
        overlap = _overlap(start, end, o_start, o_end)
        if overlap and other.field_id == placement.field.pk:
            found.append((kinds.FIELD_OVERLAP, other))
        if teams & {other.home_team_id, other.away_team_id}:
            if overlap:
                found.append((kinds.TEAM_OVERLAP, other))
            elif gap and (o_end <= start < o_end + gap or end <= o_start < end + gap):
                found.append((kinds.TEAM_REST, other))
        if overlap and refs & {row.referee_id for row in other.match_referees.all()}:
            found.append((kinds.REFEREE_OVERLAP, other))
    return found


def _dump(ripple, tournament_pk):
    accepted = sorted({(c.match.pk, c.kind) for c in ripple.collisions if c.kind != OFF_GRID})
    watched = {c.other.pk: c.other.version for c in ripple.collisions if c.other is not None}
    return signing.dumps(
        {
            "t": tournament_pk,
            "moves": [
                [m.match.pk, m.match.version, m.new_start.isoformat(), m.match.field_id]
                for m in ripple.moves
            ],
            "accepted": accepted,
            "warnings": sorted({(c.match.pk, c.kind, c.message) for c in ripple.collisions}),
            "confirm_grid": ripple.has_off_grid,
            "watched": sorted(watched.items()),
        },
        salt=TOKEN_SALT,
    )


def preview(stage, selection: dict[int, int], minutes: int) -> Ripple:
    """The ripple of shifting ``{match pk: version}`` by ``minutes``; never writes."""
    tournament = stage.league.tournament
    delta = datetime.timedelta(minutes=minutes)
    ripple = Ripple()
    rows = {
        m.pk: m
        for m in Match.objects.filter(
            pk__in=selection, stage__league__tournament=tournament
        ).select_related("stage__league__tournament__schedule_template", "field")
    }
    changes = []
    for pk, version in selection.items():
        match = rows.get(pk)
        if match is None:
            ripple.errors.append("All matches must belong to this tournament.")
        elif not shiftable(match):
            ripple.errors.append(
                f"{match.code}: only scheduled or played matches with a kickoff and field can "
                "be shifted."
            )
        else:
            changes.append(
                ScheduleChange(match, version, match.scheduled_start + delta, match.field)
            )
    if ripple.errors:
        return ripple
    try:
        placements = _fresh_changes(changes)
    except ScheduleChangeError as exc:
        ripple.errors = list(exc.errors)
        return ripple
    state = _build_preload(stage, exclude_match_ids=list(selection), include_all_fields=True)
    others = _others(tournament, set(selection))
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    old = {m.pk: m.scheduled_start for m in rows.values()}
    for placement in placements:
        match = placement.match
        ripple.moves.append(Move(match, old[match.pk], placement.start))
        found = placement_problems(placement, state, allow_unconfigured_field=True)
        ripple.errors += [f"{match.code}: {message}" for kind, message in found if kind is None]
        by_kind = {}
        for kind, other in _colliders(placement, others):
            by_kind.setdefault(kind, []).append(other)
        problems = {kind for kind, _ in found if kind}
        if rest_shortfalls(placement, state):
            problems.add(kinds.TEAM_REST)
        if blocked_overlaps(placement, state):
            problems.add(kinds.BLOCKED_PERIOD)
        for kind in sorted(problems | set(by_kind)):
            if kind in _SENTENCE_KINDS and kind not in by_kind:
                ripple.collisions += [
                    Collision(match, kind, message) for of, message in found if of == kind
                ]
                continue
            for other in by_kind.get(kind) or [None]:
                ripple.collisions.append(Collision(match, kind, _label(kind, other), other))
        for label in team_event_overlaps(placement, state, tz):
            ripple.collisions.append(
                Collision(
                    match,
                    kinds.TEAM_EVENT_OVERLAP,
                    registry.sentence(kinds.TEAM_EVENT_OVERLAP, what=label),
                )
            )
        for block in soft_blocked_overlaps(placement, state):
            ripple.collisions.append(
                Collision(
                    match,
                    registry.SOFT_BLOCK,
                    registry.sentence(registry.SOFT_BLOCK, label=_block_label(block, tz)),
                )
            )
        if match.is_played:
            ripple.collisions.append(
                Collision(match, registry.PLAYED_MATCH, registry.sentence(registry.PLAYED_MATCH))
            )
        if short_notice(placement):
            # change_schedule asks about it too: without it here the token could never apply it.
            notice = registry.sentence(registry.SHORT_NOTICE, minutes=short_notice_minutes(match))
            ripple.collisions.append(Collision(match, registry.SHORT_NOTICE, notice))
        if label := off_grid_label(placement, state):
            ripple.collisions.append(Collision(match, OFF_GRID, label))
        state.add_placement(placement)
    if not ripple.errors:
        ripple.token = _dump(ripple, tournament.pk)
    return ripple


def _label(kind, other) -> str:
    text = registry.collision(kind)
    return f"{text} {other.code}" if other is not None else text


def expand(stage, selection: dict[int, int], minutes: int, *, allowed=lambda match: True):
    """Add the colliding matches to the shift until nothing new is pulled in.

    Returns ``(selection, ripple)``. ``allowed`` keeps matches the host may not edit out.
    """
    selection = dict(selection)
    for _ in range(MAX_ROUNDS):
        ripple = preview(stage, selection, minutes)
        new = [m for m in ripple.pullable if m.pk not in selection and allowed(m)]
        if not new:
            return selection, ripple
        selection.update({m.pk: m.version for m in new})
    return selection, preview(stage, selection, minutes)


def load_token(token: str) -> dict:
    try:
        return signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.SignatureExpired as exc:
        raise PreviewExpired(["This preview has expired. Preview the shift again."]) from exc
    except signing.BadSignature as exc:
        raise ScheduleChangeError(["This preview has expired. Preview the shift again."]) from exc


def apply_moves(
    data: dict,
    matches_by_pk: dict,
    *,
    actor,
    allowed=lambda match: True,
    version_for=None,
    check_field: bool = False,
) -> list[ScheduleChange]:
    """Build ``ScheduleChange`` rows from a loaded ripple token and commit them."""
    from soccer.schedule.changes import change_schedule

    changes = []
    for pk, version, start, field_pk in data["moves"]:
        match = matches_by_pk.get(pk)
        if match is None or not allowed(match):
            raise ScheduleChangeError(["You may not change one of these matches."])
        if check_field and match.field_id != field_pk:
            raise ScheduleChangeError(
                [f"{match.code} changed. Preview the shift again."], stale=True
            )
        use_version = version_for(match) if version_for is not None else version
        changes.append(
            ScheduleChange(match, use_version, datetime.datetime.fromisoformat(start), match.field)
        )
    change_schedule(
        changes,
        actor=actor,
        accepted_problems={(pk, kind) for pk, kind in data["accepted"]},
        expected_versions=dict(data["watched"]),
        check_grid=True,
        confirm_grid=data.get("confirm_grid", False),
    )
    return changes
