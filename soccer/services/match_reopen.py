"""Host-initiated match reopen: CAS back to scheduled + audit entry + editor toast."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core.models import PendingToast, User
from soccer.inspection import tournament_tz
from soccer.models import Match
from soccer.services.match_writes import (
    cleared_payload,
    log_result_change,
    resolve_downstream_placeholders_best_effort,
    snapshot,
)

logger = logging.getLogger(__name__)

REOPENABLE_STATUSES = frozenset({Match.Status.COMPLETED, Match.Status.FORFEITED})


@dataclass
class ReopenOutcome:
    """``reason`` is None on success, else ``"terminal_mismatch"`` or ``"version_mismatch"``."""

    reason: str | None = None
    toast_queued: bool = False
    propagation_failed: bool = False

    @property
    def ok(self) -> bool:
        return self.reason is None


def reopen_match(*, match: Match, actor: User, submitted_version: int) -> ReopenOutcome:
    """Reopen a completed/forfeited match; ``match`` is refreshed in place on success.

    ``durable=True`` makes a caller's surrounding ``atomic()`` fail loudly instead of
    turning the CAS + audit + toast into a savepoint. Propagation runs after the commit.
    """
    if match.status not in REOPENABLE_STATUSES:
        return ReopenOutcome(reason="terminal_mismatch")

    before = snapshot(match)
    with transaction.atomic(durable=True):
        updated = Match.objects.filter(
            pk=match.pk, version=submitted_version, status__in=REOPENABLE_STATUSES
        ).update(**cleared_payload())
        if updated != 1:
            return ReopenOutcome(reason="version_mismatch")
        match.refresh_from_db()
        # Audit consumers tell a reopen from an amend by additional_data, not ``changes``.
        log_result_change(match, before, actor, additional_data={"event": "match_reopen"})
        toast_queued = _queue_reopen_toast(match, actor, before["reported_by_id"])

    propagation_failed = not resolve_downstream_placeholders_best_effort(
        match, actor=actor, expected_feeder_version=match.version
    )
    return ReopenOutcome(toast_queued=toast_queued, propagation_failed=propagation_failed)


def _queue_reopen_toast(match, actor, reporter_id) -> bool:
    """Warn the original reporter (unless that is the actor); True iff a toast was queued."""
    if reporter_id is None:
        logger.warning("Match %s reopened with NULL reported_by; no toast queued.", match.code)
        return False
    if reporter_id == actor.id:
        return False
    tz = tournament_tz(match.stage.league.tournament)
    local_hhmm = timezone.now().astimezone(tz).strftime("%H:%M")
    PendingToast.objects.create(
        recipient_id=reporter_id,
        level=PendingToast.Level.WARNING,
        text=f"Match {match.code} was reopened by {actor.email} ({local_hhmm}). Needs re-submission.",
    )
    return True
