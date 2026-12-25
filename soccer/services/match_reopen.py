"""Host-initiated match reopen: CAS back to scheduled + audit entry + user toast."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core.archive import lock_tournament
from core.models import Field, PendingToast, User, tournament_tz
from soccer.models import Match
from soccer.services.match_writes import (
    cleared_payload,
    commit_match_result_cas,
    propagate_result,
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
    lock, is archived; the view answers it like dispatch's archive check.
    """
    if not match.is_reopenable:
        return ReopenOutcome(reason="terminal_mismatch")

    reporter_id = match.reported_by_id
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
        if not commit_match_result_cas(
            match=match,
            payload=cleared_payload(),
            submitted_version=submitted_version,
            actor=actor,
            # Audit consumers tell a reopen from an amend by this, not by ``changes``.
            audit_extra={"event": "match_reopen"},
        ):
            return ReopenOutcome(reason="version_mismatch")
        toast_queued = _queue_reopen_toast(match, actor, reporter_id)

    propagated = propagate_result(match, actor=actor)
    match.refresh_from_db()  # its feeders may have given it other teams
    return ReopenOutcome(toast_queued=toast_queued, propagation_failed=not propagated.complete)


def _queue_reopen_toast(match, actor, reporter_id) -> bool:
    """Warn the original reporter (unless that is the actor); True iff a toast was queued."""
    if reporter_id is None:
        logger.warning("Match %s reopened with NULL reported_by; no toast queued.", match.code)
        return False
    if reporter_id == actor.id:
        return False
    tz = tournament_tz(match.stage.league.tournament)
    clock = timezone.now().astimezone(tz).strftime("%H:%M %Z")
    PendingToast.objects.create(
        recipient_id=reporter_id,
        level=PendingToast.Level.WARNING,
        text=f"Match {match.code} was reopened by {actor.email} ({clock}). Needs re-submission.",
    )
    return True
