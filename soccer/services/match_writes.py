"""Shared primitives for match write paths.

Hosts: :class:`MatchEditView`, :class:`MatchResultJSONView`,
:func:`reopen_match`. Each builds its own CAS update, but they share:

- :data:`MATCH_RESULT_AUDIT_FIELDS` — the field list snapshotted
  before/after every write to build the auditlog diff;
- :func:`resolve_downstream_placeholders_best_effort` — the post-CAS
  downstream-bracket propagation helper, with a
  ``expected_feeder_version`` staleness guard: it re-fetches under
  ``select_for_update`` and skips propagation if the feeder has
  moved past the version the caller just committed, so a stale
  in-memory snapshot cannot overwrite a newer write's downstream
  state.

Keeping these here (rather than in ``soccer/views.py``) lets the
reopen service import them without creating a views ↔ services
import cycle.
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
    "home_confirmed",
    "away_confirmed",
    "reported_by_id",
    "reported_at",
    "version",
    "updated_at",
)


def resolve_downstream_placeholders_best_effort(
    match, *, actor, expected_feeder_version: int
) -> bool:
    """Run downstream placeholder resolution in its own atomic block.

    The caller has already committed its CAS write and now wants to
    propagate the effect to dependent bracket rows. A resolver failure
    must not surface as a 500 (the caller's write stands either way),
    so we catch broadly: the resolver's ``dep.save()`` can raise
    ValidationError (model FK invariants), IntegrityError (unique
    constraints), or any runtime error under concurrent auto-placement.

    ``expected_feeder_version`` is the version the caller just wrote.
    The helper re-fetches the feeder under ``select_for_update()`` and
    SKIPS propagation when the feeder's version has moved past it —
    that is, when another writer has already written and propagated in
    the window between our CAS commit and this call. Running our
    propagation in that window would overwrite the newer writer's
    downstream state based on our stale snapshot.

    A skip is not a failure; the helper returns ``True``. Required
    parameter (no default) so callers cannot silently bypass the
    guard — every CAS path must pass the post-write version.

    Returns True on success or a deliberate skip, False on any
    exception.
    """
    try:
        with transaction.atomic():
            try:
                fresh = Match.objects.select_for_update().get(pk=match.pk)
            except Match.DoesNotExist:
                logger.exception(
                    "Feeder match pk=%s disappeared before propagation.",
                    match.pk,
                )
                return False

            if fresh.version != expected_feeder_version:
                logger.info(
                    "Feeder match %s version moved %s→%s after our write; "
                    "skipping propagation — the newer write owns "
                    "downstream state.",
                    match.code,
                    expected_feeder_version,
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
