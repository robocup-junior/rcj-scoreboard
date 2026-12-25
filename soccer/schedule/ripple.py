"""Ripple preview for shifts of one or many matches.

A shift of the selected matches by a delta gives new spans. Every collision with a match that
is not moving (field, team, rest, referee, blocked period, outside a window) is listed. The host
adds the colliding match to the shift ("shift these too", repeated until nothing new is pulled
in) or leaves the collision flagged: the shift then applies with those problems accepted and
they show in the schedule scan (``soccer.schedule.problems``).

The preview is read-only. What it found is signed into a token that carries the version of every
moved match and of every match a flagged collision points at; applying it refuses if any of them
changed in between.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.core import signing
from django.db.models import prefetch_related_objects

from soccer.models import Match
from soccer.schedule import warnings as registry
from soccer.schedule.changes import (
    ScheduleChange,
    ScheduleChangeError,
    _fresh_changes,
    change_state,
)
from soccer.schedule.occupancy import team_clash
from soccer.schedule.slot_checks import check
from soccer.schedule.timing import effective_match_duration, match_span, rest_gap

TOKEN_SALT = "soccer.ripple"
#: "Apply anyway" applies the held plan only while it is this fresh.
TOKEN_MAX_AGE = 10 * 60
EXPIRED_NOTE = "The plan you confirmed is more than 10 minutes old. Check it again."
CHANGED_NOTE = "The shift changed since you confirmed it. Check it again."
MAX_ROUNDS = 100
#: Named with the match in the way ("uses the same field at the same time as M3"), not with the
#: sentence a hand edit shows.
_NAMED_KINDS = registry.RED_CONFIRMABLE_KINDS - {registry.PLAYED_MATCH} | {
    registry.FIELD_OVERLAP,
    registry.TEAM_REST,
    registry.BLOCKED_PERIOD,
}


@dataclass(frozen=True)
class Collision:
    match: Match  # a moved match
    kind: str
    message: str
    other: Match | None = None  # the match that is not moving, when there is one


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
    a played one. It needs a kickoff and a table to shift from."""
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


def _colliders(placement, others) -> dict[str, list[Match]]:
    """``{kind: matches}``: the matches that are not moving and clash with the new slot."""
    match = placement.match
    span = placement.start, placement.start + effective_match_duration(match)
    gap = rest_gap(match.stage.league)
    teams = {match.home_team_id, match.away_team_id} - {None}
    refs = {ref.pk for ref, _ in placement.assignments}
    found: dict[str, list[Match]] = {}
    for other in others:
        # An overlap clashes on a shared table, team or referee; too short a rest only for a team.
        clash = team_clash(span, match_span(other), gap)
        overlap = clash == registry.TEAM_OVERLAP
        if overlap and other.field_id == placement.field.pk:
            found.setdefault(registry.FIELD_OVERLAP, []).append(other)
        if clash and teams & {other.home_team_id, other.away_team_id}:
            found.setdefault(clash, []).append(other)
        if overlap and refs & {row.referee_id for row in other.match_referees.all()}:
            found.setdefault(registry.REFEREE_OVERLAP, []).append(other)
    return found


def _dump(ripple, tournament_pk):
    accepted = sorted({(c.match.pk, c.kind) for c in ripple.collisions})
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
        for m in Match.objects.filter(pk__in=selection, stage__league__tournament=tournament)
        .with_timing()
        .select_related("field")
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
    state = change_state(placements)
    others = sorted(state.fixed_matches, key=lambda match: match.pk)
    prefetch_related_objects(others, "match_referees")
    found: dict[int, list] = {placement.match.pk: [] for placement in placements}
    for finding in check(placements, state):
        found[finding.match.pk].append(finding)
    for placement in placements:
        match = placement.match
        ripple.moves.append(Move(match, match.scheduled_start, placement.start))
        ripple.errors += [f.line for f in found[match.pk] if f.kind is None]
        ripple.collisions += _collisions(match, found[match.pk], _colliders(placement, others))
    if not ripple.errors:
        ripple.token = _dump(ripple, tournament.pk)
    return ripple


def _collisions(match, findings, colliders) -> list[Collision]:
    """The clashes per match in the way, then the warnings, one per calendar item."""
    clashes = {f.kind for f in findings if f.kind in _NAMED_KINDS} | colliders.keys()
    rows = []
    for kind in sorted(clashes):
        text = registry.collision(kind)
        rows += [
            Collision(match, kind, f"{text} {other.code}", other)
            for other in colliders.get(kind, ())
        ] or [Collision(match, kind, text)]
    for finding in findings:
        kind = finding.kind
        if kind == registry.TEAM_EVENT_OVERLAP:
            messages = [registry.sentence(kind, what=what) for what in finding.details]
        elif kind == registry.SOFT_BLOCK:
            messages = [registry.sentence(kind, label=label) for label in finding.details]
        elif kind == registry.OFF_GRID:
            messages = [finding.note]
        elif kind in (registry.PLAYED_MATCH, registry.SHORT_NOTICE):
            messages = [finding.message]
        else:
            # Named above, or not offered: ``change_schedule`` refuses a shift past a feeder.
            continue
        rows += [Collision(match, kind, message) for message in messages]
    return rows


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
