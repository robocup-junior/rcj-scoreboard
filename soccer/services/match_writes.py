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


def resolve_downstream_placeholders_best_effort(match, *, actor) -> bool:
    """Run downstream placeholder resolution in its own atomic block.

    The caller has already committed (or is about to commit) its own
    write; a resolver failure must not surface as a 500 that makes the
    user think their edit was lost. We catch broadly because the
    resolver's ``dep.save()`` can raise ValidationError (model FK
    invariants), IntegrityError (unique constraints), or any runtime
    error under concurrent auto-placement. The feeder write stands;
    downstream rows just don't get the propagation.

    Returns True on success, False on any failure — callers decide how
    to surface that (flash for HTML, JSON flag for the API).
    """
    try:
        with transaction.atomic():
            resolve_downstream_placeholders(match, actor=actor)
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for feeder %s; "
            "feeder write stood, dependent matches not updated.",
            match.code,
        )
        return False
    return True
