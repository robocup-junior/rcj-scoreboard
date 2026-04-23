"""Shared primitives for match write paths.

Hosts: :class:`MatchEditView`, :class:`MatchResultJSONView`,
:func:`reopen_match`. Each builds its own CAS update, but they share:

- the audit-diff field list;
- the best-effort downstream-placeholder propagation helper.

Keeping these here (rather than in ``soccer/views.py``) lets the
reopen service import them without creating a views ↔ services import
cycle.
"""

from __future__ import annotations

import logging

from django.db import transaction

from soccer.fixtures import resolve_downstream_placeholders
from soccer.models import Match

logger = logging.getLogger(__name__)

# Mutable Match fields snapshotted around every result-write CAS, used
# to build the auditlog diff. A field added here protects every write
# path at once — do not shadow-copy the tuple into an individual view
# or service.
MATCH_RESULT_AUDIT_FIELDS = (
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


def resolve_downstream_placeholders_best_effort(match, *, actor, expected_version=None) -> bool:
    """Run downstream placeholder resolution in its own atomic block.

    The caller has already committed (or is about to commit) its own
    write; a resolver failure must not surface as a 500 that makes the
    user think their edit was lost. We catch broadly because the
    resolver's ``dep.save()`` can raise ValidationError (model FK
    invariants), IntegrityError (unique constraints), or any runtime
    error under concurrent auto-placement. The feeder write stands;
    downstream rows just don't get the propagation.

    ``expected_version`` opts into a staleness guard: the helper
    re-fetches the feeder under ``select_for_update()`` and skips
    propagation when the feeder's version has moved past it. The
    guard prevents this race: caller commits feeder at v=N, another
    editor immediately writes and propagates v=N+1, then this
    helper's propagation (still holding a stale in-memory snapshot
    of v=N) clears downstream slots the newer write owned. When the
    guard skips, it returns ``True`` (not a failure — the newer
    write's propagation already owns the downstream state).

    Returns True on success or a deliberate skip, False on any
    exception.
    """
    try:
        with transaction.atomic():
            if expected_version is None:
                resolve_downstream_placeholders(match, actor=actor)
                return True

            try:
                fresh = Match.objects.select_for_update().get(pk=match.pk)
            except Match.DoesNotExist:
                logger.exception(
                    "Feeder match pk=%s disappeared before propagation.",
                    match.pk,
                )
                return False

            if fresh.version != expected_version:
                logger.info(
                    "Feeder match %s version moved %s→%s after our write; "
                    "skipping propagation — the newer write owns "
                    "downstream state.",
                    match.code,
                    expected_version,
                    fresh.version,
                )
                return True

            # Use the fresh (locked) instance so the resolver reads
            # the row exactly as it exists now, not a possibly-stale
            # in-memory copy.
            resolve_downstream_placeholders(fresh, actor=actor)
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for feeder %s; "
            "feeder write stood, dependent matches not updated.",
            match.code,
        )
        return False
    return True
