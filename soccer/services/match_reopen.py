"""Match reopen service (#29).

Single public entry point :func:`reopen_match`. Keeps the reopen
transaction out of the view so any future caller (e.g. an API
endpoint) can wrap it without reimplementing the CAS + auditlog +
toast dance.

Transactional contract
----------------------
The CAS + audit log + toast queue all run inside one
``transaction.atomic(durable=True)`` block, so the invariant "if the
row shows scheduled, the audit entry exists and (when applicable) the
toast row exists" holds. The ``durable=True`` marker means this
block cannot be called inside another ``atomic()``:

- Any view that routes to this service must opt out of
  ``ATOMIC_REQUESTS`` (see :class:`soccer.views.MatchReopenView`'s
  ``transaction.non_atomic_requests`` decorator).
- A future bulk-reopen caller wrapping this in its own atomic would
  raise ``RuntimeError`` — intentional, so the API cannot silently
  downgrade to a savepoint.

Downstream placeholder propagation runs *after* the outer commit,
uses the post-CAS version as a staleness guard (see
:func:`soccer.services.match_writes.resolve_downstream_placeholders_best_effort`),
and is explicitly best-effort — a failure leaves dependent rows stale
and surfaces via :attr:`ReopenOutcome.propagation_failed`, but does
not roll the reopen back.
"""

from __future__ import annotations

import logging
import zoneinfo
from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.models import PendingToast, User
from soccer.models import Match
from soccer.services.match_writes import (
    MATCH_RESULT_AUDIT_FIELDS,
    resolve_downstream_placeholders_best_effort,
)

logger = logging.getLogger(__name__)

_REOPENABLE_STATUSES = (Match.Status.COMPLETED, Match.Status.FORFEITED)


@dataclass
class ReopenOutcome:
    """Return value of :func:`reopen_match`.

    ``reason`` is ``None`` on success; otherwise one of
    ``"terminal_mismatch"`` or ``"version_mismatch"``. ``ok`` is
    derived for callers that prefer a boolean branch.
    """

    reason: str | None = None
    toast_queued: bool = False
    propagation_failed: bool = False

    @property
    def ok(self) -> bool:
        return self.reason is None


def reopen_match(*, match: Match, actor: User, submitted_version: int) -> ReopenOutcome:
    """Reopen a completed/forfeited match.

    On success, ``match`` is refreshed in place to the now-scheduled
    row. On failure ``match`` is unchanged. Returns a
    :class:`ReopenOutcome` whose ``reason`` is:

    - ``"terminal_mismatch"`` when the match is not in a reopenable
      status (only completed/forfeited can be reopened in v1);
    - ``"version_mismatch"`` when the optimistic-lock CAS missed
      (someone else wrote to the row after the caller fetched it);
    - ``None`` on success.
    """
    if match.status not in _REOPENABLE_STATUSES:
        return ReopenOutcome(reason="terminal_mismatch")

    tournament = match.stage.league.tournament
    pre_snapshot = {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}
    pre_reporter_id = match.reported_by_id

    # ``durable=True`` rejects a caller that already opened an outer
    # transaction.atomic() — otherwise our block becomes a nested
    # SAVEPOINT, the docstring's "outer commit" promise becomes a lie
    # (the real commit is the caller's), and the post-atomic
    # propagation below would run before the reopen is actually
    # durable on disk. The reopen service is designed for the
    # request/response path (no surrounding ATOMIC_REQUESTS); a future
    # bulk-reopen command must reshape the API rather than silently
    # downgrade atomicity.
    with transaction.atomic(durable=True):
        updated = Match.objects.filter(
            pk=match.pk,
            version=submitted_version,
            status__in=_REOPENABLE_STATUSES,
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
        # Audit consumers (admin UI, export/reporting) distinguish reopen
        # from a normal amend via additional_data — NOT via a synthetic
        # key in `changes`, which must stay a pure model-field diff so
        # consumers iterating it can trust every key resolves via
        # Match._meta.get_field().
        LogEntry.objects.log_create(
            match,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes=changes,
            additional_data={"event": "match_reopen"},
        )

        toast_queued = _queue_reopen_toast(
            match_code=match.code,
            actor=actor,
            tournament_slug=tournament.slug,
            tournament_tz=tournament.timezone,
            pre_reporter_id=pre_reporter_id,
        )

    # Propagation runs outside the outer transaction on purpose: it
    # can fail (dependent row already terminal, concurrent write) and
    # we want the reopen to stand in that case. The helper opens its
    # own atomic, re-fetches under select_for_update, and compares
    # against ``expected_feeder_version`` — if another writer has
    # advanced the feeder past the version we just committed, the
    # helper SKIPS propagation (logs it) instead of clearing
    # dependents from our stale memory. A skip is not a failure; the
    # newer write's own propagation owns the downstream state.
    propagation_failed = not resolve_downstream_placeholders_best_effort(
        match, actor=actor, expected_feeder_version=match.version
    )

    return ReopenOutcome(
        toast_queued=toast_queued,
        propagation_failed=propagation_failed,
    )


def _queue_reopen_toast(
    *,
    match_code: str,
    actor: User,
    tournament_slug: str,
    tournament_tz: str,
    pre_reporter_id: int | None,
) -> bool:
    """Queue a PendingToast for the original reporter, if any.

    Takes the tournament's ``slug`` (for the invalid-tz warn log) and
    ``timezone`` (for the HH:MM stamp) as plain strings — the helper
    contract should not imply it needs the full tournament object.

    Returns ``True`` iff a row was created. Suppresses:
    - the defensive NULL-reporter branch (logs a warning so the
      anomaly is visible; the reopen still stands);
    - the self-reopen branch (actor was also the reporter).
    """
    if pre_reporter_id is None:
        logger.warning(
            "Match %s reopened with NULL reported_by; no toast queued.",
            match_code,
        )
        return False
    if pre_reporter_id == actor.id:
        return False

    try:
        tz = zoneinfo.ZoneInfo(tournament_tz)
    except zoneinfo.ZoneInfoNotFoundError:
        logger.warning(
            "Tournament %s has invalid timezone %r; using UTC for toast timestamp.",
            tournament_slug,
            tournament_tz,
        )
        tz = zoneinfo.ZoneInfo("UTC")
    local_hhmm = timezone.now().astimezone(tz).strftime("%H:%M")

    text = f"Match {match_code} was reopened by {actor.email} ({local_hhmm}). Needs re-submission."
    PendingToast.objects.create(
        recipient_id=pre_reporter_id,
        level=PendingToast.Level.WARNING,
        text=text,
    )
    return True
