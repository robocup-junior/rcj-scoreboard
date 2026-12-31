"""Host-initiated match reopen: CAS back to scheduled + audit entry + user toast."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core.archive import lock_tournament
from core.models import Field, PendingToast, User, tournament_tz
from soccer.models import Match
from soccer.services import live_push
from soccer.services.match_writes import (
    cleared_payload,
    log_result_change,
    resolve_downstream_placeholders_best_effort,
    snapshot,
)

logger = logging.getLogger(__name__)


@dataclass
class ReopenOutcome:
    """``reason`` is None on success, else ``"terminal_mismatch"``, ``"version_mismatch"`` or
    ``"field_not_shared"`` (``message`` says why)."""

    reason: str | None = None
    message: str = ""
    toast_queued: bool = False
    propagation_failed: bool = False

    @property
    def ok(self) -> bool:
        return self.reason is None


def reopen_match(*, match: Match, actor: User, submitted_version: int) -> ReopenOutcome:
    """Reopen a completed/forfeited match; ``match`` is refreshed in place on success.

    ``durable=True`` makes a caller's surrounding ``atomic()`` fail loudly instead of
    turning the CAS + audit + toast into a savepoint. Propagation runs after the commit.
    Raises ``core.archive.TournamentArchived`` when the tournament, read under its row
    lock, is archived (#213); the view answers it like dispatch's archive check.
    """
    if not match.is_reopenable:
        return ReopenOutcome(reason="terminal_mismatch")

    before = snapshot(match)
    with transaction.atomic(durable=True):
        # Field sharing edits and schedule writers hold this row too, so the field's
        # leagues can't change between the check below and the reopen.
        lock_tournament(match.stage.league.tournament_id)
        if (
            match.field_id
            and not Field.usable_by(match.stage.league).filter(pk=match.field_id).exists()
        ):
            league = match.stage.league
            return ReopenOutcome(
                reason="field_not_shared",
                message=(
                    f"Field {match.field.name} no longer serves league {league.abbrev}: "
                    f"share the field with {league.abbrev} again or move the match first."
                ),
            )
        updated = Match.objects.filter(
            pk=match.pk, version=submitted_version, status__in=Match.REOPENABLE_STATUSES
        ).update(**cleared_payload())
        if updated != 1:
            return ReopenOutcome(reason="version_mismatch")
        match.refresh_from_db()
        # Audit consumers tell a reopen from an amend by additional_data, not ``changes``.
        log_result_change(match, before, actor, additional_data={"event": "match_reopen"})
        toast_queued = tell_reporter(
            match,
            actor,
            before["reported_by_id"],
            f"Match {match.code} was reopened by {actor.email}",
            "Needs re-submission.",
        )
        live_push.push(match.pk)

    propagation_failed = not resolve_downstream_placeholders_best_effort(
        match, actor=actor, expected_feeder_version=match.version
    )
    return ReopenOutcome(toast_queued=toast_queued, propagation_failed=propagation_failed)


def tell_reporter(match, actor, reporter_id, happened: str, todo: str = "") -> bool:
    """Warn whoever entered the result that is gone (unless that is the actor): ``happened``, the
    time, ``todo``. True iff a toast was queued."""
    if reporter_id is None:
        logger.warning("Match %s: the result had no reported_by; no toast queued.", match.code)
        return False
    if reporter_id == actor.id:
        return False
    tz = tournament_tz(match.stage.league.tournament)
    clock = timezone.now().astimezone(tz).strftime("%H:%M %Z")
    PendingToast.objects.create(
        recipient_id=reporter_id,
        level=PendingToast.Level.WARNING,
        text=f"{happened} ({clock}). {todo}".strip(),
    )
    return True
