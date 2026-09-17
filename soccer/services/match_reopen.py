"""Host-initiated match reopen: CAS back to scheduled + audit entry + editor toast."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.models import PendingToast, User
from soccer.inspection import tournament_tz
from soccer.models import Match
from soccer.services.match_writes import (
    MATCH_RESULT_AUDIT_FIELDS,
    resolve_downstream_placeholders_best_effort,
)

logger = logging.getLogger(__name__)

_REOPENABLE_STATUSES = (Match.Status.COMPLETED, Match.Status.FORFEITED)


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

    The CAS, audit entry and toast commit together in a ``durable`` block, so a caller
    wrapping this in its own ``atomic()`` gets a ``RuntimeError`` rather than a silent
    savepoint. Propagation runs after the commit and is best-effort.
    """
    if match.status not in _REOPENABLE_STATUSES:
        return ReopenOutcome(reason="terminal_mismatch")

    tournament = match.stage.league.tournament
    pre_snapshot = {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}
    pre_reporter_id = match.reported_by_id

    with transaction.atomic(durable=True):
        updated = Match.objects.filter(
            pk=match.pk, version=submitted_version, status__in=_REOPENABLE_STATUSES
        ).update(
            status=Match.Status.SCHEDULED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
            reported_by=None,
            reported_at=None,
            comment="",
            home_confirmed=False,
            away_confirmed=False,
            version=F("version") + 1,
            updated_at=timezone.now(),
        )
        if updated != 1:
            return ReopenOutcome(reason="version_mismatch")
        match.refresh_from_db()
        changes = {
            f: [str(pre_snapshot[f]), str(getattr(match, f))]
            for f in MATCH_RESULT_AUDIT_FIELDS
            if pre_snapshot[f] != getattr(match, f)
        }
        # Audit consumers tell a reopen from an amend via additional_data, so
        # ``changes`` stays a pure model-field diff.
        LogEntry.objects.log_create(
            match,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes=changes,
            additional_data={"event": "match_reopen"},
        )
        toast_queued = _queue_reopen_toast(match.code, actor, tournament, pre_reporter_id)

    propagation_failed = not resolve_downstream_placeholders_best_effort(
        match, actor=actor, expected_feeder_version=match.version
    )
    return ReopenOutcome(toast_queued=toast_queued, propagation_failed=propagation_failed)


def _queue_reopen_toast(match_code, actor, tournament, pre_reporter_id) -> bool:
    """Warn the original reporter (unless that is the actor); True iff a toast was queued."""
    if pre_reporter_id is None:
        logger.warning("Match %s reopened with NULL reported_by; no toast queued.", match_code)
        return False
    if pre_reporter_id == actor.id:
        return False
    local_hhmm = timezone.now().astimezone(tournament_tz(tournament)).strftime("%H:%M")
    PendingToast.objects.create(
        recipient_id=pre_reporter_id,
        level=PendingToast.Level.WARNING,
        text=(
            f"Match {match_code} was reopened by {actor.email} ({local_hhmm}). Needs re-submission."
        ),
    )
    return True
