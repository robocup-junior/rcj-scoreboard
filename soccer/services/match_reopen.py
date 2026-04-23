"""Match reopen service (#29).

Single public entry point :func:`reopen_match`. Keeps the reopen
transaction out of the view so any future caller (e.g. an API
endpoint) can wrap it without reimplementing the CAS + auditlog +
toast dance.

The CAS + audit log + toast queue all run inside one
:func:`django.db.transaction.atomic` block, so the invariant "if the
row shows scheduled, the audit entry exists and (when applicable) the
toast row exists" holds. Downstream placeholder propagation runs
*after* the outer commit and is explicitly best-effort — a failure
leaves dependent rows stale and surfaces via
:attr:`ReopenOutcome.propagation_failed`, but does not roll the
reopen back.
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
from soccer.fixtures import resolve_downstream_placeholders
from soccer.models import Match

logger = logging.getLogger(__name__)

# Fields snapshotted pre-CAS to build the auditlog diff. Deliberately
# narrower than MATCH_RESULT_AUDIT_FIELDS in soccer.views — reopen
# writes a fixed shape, so only these fields can change.
_REOPEN_AUDIT_FIELDS = (
    "status",
    "home_goals",
    "away_goals",
    "home_points",
    "away_points",
    "comment",
    "reported_by_id",
    "reported_at",
    "version",
    "updated_at",
)

_REOPENABLE_STATUSES = (Match.Status.COMPLETED, Match.Status.FORFEITED)


@dataclass
class ReopenOutcome:
    """Return value of :func:`reopen_match`.

    ``match`` is always the caller's ``match`` object; on success it
    has been refreshed from the DB in place. On a CAS miss it is
    unchanged.
    """

    ok: bool
    match: Match
    reason: str | None = None
    toast_queued: bool = False
    propagation_failed: bool = False


def reopen_match(*, match: Match, actor: User, submitted_version: int) -> ReopenOutcome:
    """Reopen a completed/forfeited match.

    Returns a :class:`ReopenOutcome`. ``reason`` is:

    - ``"terminal_mismatch"`` when the match is not in a reopenable
      status (only completed/forfeited can be reopened in v1);
    - ``"version_mismatch"`` when the optimistic-lock CAS missed
      (someone else wrote to the row after the caller fetched it);
    - ``None`` on success.
    """
    if match.status not in _REOPENABLE_STATUSES:
        return ReopenOutcome(ok=False, match=match, reason="terminal_mismatch")

    tournament = match.stage.league.tournament
    pre_snapshot = {f: getattr(match, f) for f in _REOPEN_AUDIT_FIELDS}
    pre_reporter_id = match.reported_by_id

    with transaction.atomic():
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
            version=F("version") + 1,
            updated_at=timezone.now(),
        )
        if updated != 1:
            return ReopenOutcome(ok=False, match=match, reason="version_mismatch")

        match.refresh_from_db()

        changes = {
            f: [str(pre_snapshot[f]), str(getattr(match, f))]
            for f in _REOPEN_AUDIT_FIELDS
            if pre_snapshot[f] != getattr(match, f)
        }
        # Synthetic marker — #38 will formalise the tag vocabulary.
        # Any consumer can detect a reopen today via
        # ``entry.changes_dict["__action__"][1] == "reopen"``.
        changes["__action__"] = ["", "reopen"]
        LogEntry.objects.log_create(
            match,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes=changes,
        )

        toast_queued = _queue_reopen_toast(
            match=match,
            actor=actor,
            tournament=tournament,
            pre_reporter_id=pre_reporter_id,
        )

    # Propagation runs outside the outer transaction on purpose: it
    # can fail (dependent row already terminal, concurrent write) and
    # we want the reopen to stand in that case. Keeping it inside the
    # atomic block would look transactional but the nested savepoint
    # would silently absorb the failure — the stale-dependent state
    # would commit either way. Surface it via the outcome instead.
    propagation_failed = not _propagate_downstream(match, actor=actor)

    return ReopenOutcome(
        ok=True,
        match=match,
        toast_queued=toast_queued,
        propagation_failed=propagation_failed,
    )


def _queue_reopen_toast(*, match, actor, tournament, pre_reporter_id) -> bool:
    """Queue a PendingToast for the original reporter, if any.

    Returns ``True`` iff a row was created. Suppresses:
    - the defensive NULL-reporter branch (logs a warning so the
      anomaly is visible; the reopen still stands);
    - the self-reopen branch (actor was also the reporter).
    """
    if pre_reporter_id is None:
        logger.warning(
            "Match %s reopened with NULL reported_by; no toast queued.",
            match.code,
        )
        return False
    if pre_reporter_id == actor.id:
        return False

    try:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        logger.warning(
            "Tournament %s has invalid timezone %r; using UTC for toast timestamp.",
            tournament.slug,
            tournament.timezone,
        )
        tz = zoneinfo.ZoneInfo("UTC")
    local_hhmm = timezone.now().astimezone(tz).strftime("%H:%M")

    text = f"Match {match.code} was reopened by {actor.email} ({local_hhmm}). Needs re-submission."
    PendingToast.objects.create(
        recipient_id=pre_reporter_id,
        level="warning",
        text=text,
    )
    return True


def _propagate_downstream(match, *, actor) -> bool:
    """Run downstream placeholder resolution in its own atomic block.

    Mirrors
    :func:`soccer.views.resolve_downstream_placeholders_best_effort`
    but stays inside this module to keep the service self-contained.
    Returns ``True`` on success, ``False`` on any failure — callers
    decide how to surface that. The reopen itself stands either way.
    """
    try:
        with transaction.atomic():
            resolve_downstream_placeholders(match, actor=actor)
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for reopened "
            "feeder %s; feeder reopen stood, dependent matches not updated.",
            match.code,
        )
        return False
    return True
