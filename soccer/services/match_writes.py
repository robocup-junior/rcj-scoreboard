"""Saving a match result: the one path of the match page, the results desk and the referee app.

``save_result`` does all of it. The referee app commits under its token's lock, so it calls the two
halves itself: ``commit_result`` (validate, version check, audit entry), then ``follow_up`` (what a
saved result sets off: the bracket, the next Swiss round). Reading a submitted result is
``soccer.services.result_requests``.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from typing import NamedTuple

from auditlog.diff import model_instance_diff
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from prometheus_client import Counter

from core.activity.audit import log_change
from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageRound
from soccer.fixtures.common import DependentAlreadyPlayed
from soccer.fixtures.resolve import refill_from_feeders, resolve_downstream_placeholders
from soccer.models import Match
from soccer.services.swiss_auto_pair import auto_pair_next_round

logger = logging.getLogger(__name__)
MATCH_WRITES = Counter("rcj_match_writes_total", "Committed soccer result writes and reopens.")

# Snapshotted around every CAS write: ``update()`` skips the auditlog signal.
MATCH_RESULT_AUDIT_FIELDS = (
    "status",
    "home_goals",
    "away_goals",
    "home_points",
    "away_points",
    "comment",
    "comment_about_home",
    "comment_about_away",
    "home_confirmed",
    "away_confirmed",
    "reported_by_id",
    "reported_at",
    "device_submitted_at",
    # Not ``version``: Match is audit-registered with exclude_fields=["version"].
    "updated_at",
)

# PostgreSQL int4 upper bound: larger binds fail at the driver, so clamp before any query.
MAX_INT4 = 2_147_483_647


class InvalidResult(Exception):
    """The match would break its own rules with this result; ``errors`` is ``{field: [messages]}``."""

    def __init__(self, errors):
        super().__init__(str(errors))
        self.errors = errors


@dataclass(frozen=True)
class FollowUp:
    """What a saved result set off."""

    #: Bracket rows that wait for this match were left as they are.
    propagation_failed: bool
    #: Codes of the matches the result made playable (both teams now set).
    unlocked: list[str]
    #: The Swiss round that was paired automatically.
    paired_round: StageRound | None


def save_result(match, payload, *, version, actor, confirmed=()) -> FollowUp | None:
    """Save the result and everything that follows from it; None when the row changed since
    ``version``. ``confirmed``: codes of the warnings the user confirmed, for the audit entry.
    Raises like ``commit_result``."""
    audit = {"confirmed_warnings": sorted(confirmed)} if confirmed else None
    if not commit_result(match, payload, version=version, actor=actor, audit=audit):
        return None
    return follow_up(match, actor=actor)


def commit_result(match, payload, *, version, actor, audit=None) -> bool:
    """Validate and write; False when the row changed since ``version``.

    Raises ``InvalidResult``, or ``core.archive.TournamentArchived`` (see
    ``commit_match_result_cas``).
    """
    # ``update()`` bypasses ``save()``: the model's rules run on a copy, so the caller's instance
    # stays untouched for the audit diff.
    shadow = copy.copy(match)
    for key, value in payload.items():
        if key != "version":
            setattr(shadow, key, value)
    if errors := shadow._validation_errors(shadow._stored_values()):
        raise InvalidResult(errors)
    return commit_match_result_cas(
        match=match, payload=payload, submitted_version=version, actor=actor, audit_extra=audit
    )


def follow_up(match, *, actor) -> FollowUp:
    """What the committed result of ``match`` sets off. Best effort: the result stands."""
    propagated = propagate_result(match, actor=actor)
    return FollowUp(
        propagation_failed=not propagated.complete,
        unlocked=propagated.unlocked,
        paired_round=auto_pair_next_round(match, actor=actor),
    )


class Propagation(NamedTuple):
    """What reached the bracket rows that wait for a match."""

    #: False when a row that should have changed was left as it was.
    complete: bool
    #: Codes of the matches it made playable (both teams now set).
    unlocked: list[str]


def propagate_result(match, *, actor) -> Propagation:
    """Put the committed result of ``match`` into the bracket rows that wait for it.

    Nothing is written on an exception, or when the tournament was archived after the feeder write
    committed. A dependent that is already played keeps its teams; the others are written, and the
    propagation is not complete. A match that is scheduled again (reopened) first takes its own
    teams from its feeders.
    """
    unlocked: list[str] = []
    complete = True
    try:
        with transaction.atomic():
            # Tournament before match rows, the order every referee assignment write takes:
            # propagation may unassign a referee whose conflict a filled slot reveals.
            try:
                lock_tournament(match.stage.league.tournament_id)
            except TournamentArchived:
                logger.warning(
                    "Tournament archived before propagation from feeder %s; skipped.",
                    match.code,
                )
                return Propagation(False, [])
            fresh = Match.objects.select_for_update().get(pk=match.pk)
            # A newer write already owns the downstream state; skipping is not a failure.
            if fresh.version != match.version:
                logger.info(
                    "Feeder match %s version moved %s→%s; skipping propagation.",
                    match.code,
                    match.version,
                    fresh.version,
                )
                return Propagation(True, [])
            if fresh.status == Match.Status.SCHEDULED:
                refill_from_feeders(fresh, actor=actor)
            try:
                resolve_downstream_placeholders(fresh, actor=actor, unlocked=unlocked)
            except DependentAlreadyPlayed as exc:
                # Caught inside the transaction, so the dependents still to play are committed.
                logger.warning("%s", exc.messages[0])
                complete = False
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for feeder %s; feeder write stood.",
            match.code,
        )
        return Propagation(False, [])
    return Propagation(complete, unlocked)


def snapshot(match):
    return {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}


def log_result_change(match, before, actor, *, additional_data=None):
    """Audit the result change and count it once the outer transaction commits."""
    transaction.on_commit(MATCH_WRITES.inc)
    # The same diff auditlog's signal would write (field names, ``None`` and datetimes as
    # elsewhere in the log), so result entries read like every other entry.
    was = copy.copy(match)
    for name, value in before.items():
        setattr(was, name, value)
    changes = (
        model_instance_diff(
            was,
            match,
            fields_to_check=[
                match._meta.get_field(name).name for name in MATCH_RESULT_AUDIT_FIELDS
            ],
        )
        or {}
    )
    log_change(match, actor=actor, changes=changes, extra=additional_data)


def commit_match_result_cas(*, match, payload, submitted_version, actor, audit_extra=None) -> bool:
    """``UPDATE ... WHERE pk AND version``; on success refresh ``match``, audit, return True.

    The row must also still have the status ``match`` was loaded with, and both teams for a result:
    not every write of those moves the version.
    Raises ``core.archive.TournamentArchived`` when the tournament, read under its row
    lock, is archived: the view's dispatch check ran before that lock.
    Markers for the log entry come from the caller's ``core.activity.audit.audit_context``.
    """
    before = snapshot(match)
    rows = Match.objects.filter(pk=match.pk, version=submitted_version, status=match.status)
    if payload["status"] in Match.REPORTED_STATUSES:
        rows = rows.filter(home_team__isnull=False, away_team__isnull=False)
    with transaction.atomic():
        lock_tournament(match.stage.league.tournament_id)
        # Same lock as stage-level destructive operations (unfreeze, fixture generation),
        # so they cannot wipe the row between the CAS and the "Saved" response.
        Stage.objects.select_for_update().filter(pk=match.stage_id).get()
        if rows.update(**payload) != 1:
            return False
        match.refresh_from_db()
        log_result_change(match, before, actor, additional_data=audit_extra)
    return True


def cleared_payload(status=Match.Status.SCHEDULED, **overrides):
    """CAS payload moving to ``status`` with every result field (and confirmation) cleared."""
    return {
        "status": status,
        "home_goals": None,
        "away_goals": None,
        "home_points": None,
        "away_points": None,
        "comment": "",
        "comment_about_home": False,
        "comment_about_away": False,
        "home_confirmed": False,
        "away_confirmed": False,
        "reported_by": None,
        "reported_at": None,
        "device_submitted_at": None,
        "version": F("version") + 1,
        "updated_at": timezone.now(),
        **overrides,
    }


def comment_marks(match, comment, team_ids) -> dict:
    """Payload fields marking which of the match's teams ``comment`` is about. Ids of
    other teams are ignored; an empty comment marks no team."""
    ids = set(team_ids) if (comment or "").strip() else set()
    return {
        "comment_about_home": match.home_team_id is not None and match.home_team_id in ids,
        "comment_about_away": match.away_team_id is not None and match.away_team_id in ids,
    }


def completion_payload(
    match,
    home_goals,
    away_goals,
    comment,
    reporter,
    *,
    comment_teams=(),
    home_confirmed=False,
    away_confirmed=False,
    home_points=None,
    away_points=None,
    device_submitted_at=None,
):
    """CAS payload completing ``match`` with a score.

    Points follow the league's scheme from the ACTUAL goals unless both are given (a result
    awarded by hand; ``result_warnings`` asks for a confirmation when they disagree).
    """
    if home_points is None or away_points is None:
        home_points, away_points = Match.auto_points_for(
            home_goals, away_goals, match.stage.league.scoring()
        )
    payload = cleared_payload(
        Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        home_points=home_points,
        away_points=away_points,
        comment=comment,
        home_confirmed=home_confirmed,
        away_confirmed=away_confirmed,
        reported_by=reporter,
        device_submitted_at=device_submitted_at,
        **comment_marks(match, comment, comment_teams),
    )
    payload["reported_at"] = payload["updated_at"]
    return payload


def parse_version(post) -> int | None:
    """The optimistic-lock ``version`` off a form POST; None for garbage or out-of-range."""
    try:
        value = int(post.get("version", ""))
    except TypeError, ValueError:
        return None
    return value if 0 <= value <= MAX_INT4 else None
