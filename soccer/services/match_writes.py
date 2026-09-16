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

import copy
import logging

from auditlog.models import LogEntry
from django.db import transaction

from core.models import Stage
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


# PostgreSQL int4 upper bound. Any user-supplied integer that reaches a
# CAS filter or goals field must be capped before the query: PG rejects
# out-of-range binds at the driver level and surfaces as a 500 unless
# we clamp. Used by `coerce_nonneg_int` (JSON goals / version) and by
# `MatchReopenView._parse_version` (form version); the former returns a
# per-field error, the latter routes to the 409-conflict template.
MAX_INT4 = 2_147_483_647


def shadow_validate_match_payload(match, payload):
    """Apply ``payload`` to a copy of ``match`` and return per-field errors.

    QuerySet.update() bypasses Match.save() and therefore the model's
    invariant checks, so write paths must run this manually before the
    CAS to surface things like the single-elim no-tie rule. The shadow
    copy keeps the caller's ``match`` reference clean for the auditlog
    diff that follows.

    Returns the dict ``Match._validation_errors()`` returns; empty when
    the payload is valid.
    """
    shadow = copy.copy(match)
    for key, value in payload.items():
        if key == "version":
            continue
        setattr(shadow, key, value)
    return shadow._validation_errors()


def commit_match_result_cas(*, match, payload, submitted_version, actor, extra_filters=None):
    """Run the optimistic-lock CAS write for a match-result update.

    Snapshots MATCH_RESULT_AUDIT_FIELDS, executes the filtered
    ``Match.objects.filter(...).update(**payload)`` inside an atomic block,
    refreshes ``match`` in place on success, and emits an explicit auditlog
    entry (``QuerySet.update()`` bypasses the auditlog pre_save signal).

    ``extra_filters`` lets the JSON endpoint require status=SCHEDULED and
    both teams resolved at the moment of the write — those keep the WHERE
    clause aligned with the endpoint's pre-checks so a stale/changed row
    cannot be silently overwritten. /edit/ does not need them; the form
    flow accepts every transition the state machine allows.

    On success: refreshes ``match`` in place from the DB and returns True.
    On a CAS miss: returns False and leaves ``match`` unchanged; callers
    that need current row state for a 409 response must re-fetch.

    A per-stage ``SELECT FOR UPDATE`` is taken before the CAS so the
    write serialises with stage-level destructive operations (unfreeze,
    fixture generation) that take the same lock. Without this, an
    editor's successful save could be immediately undone by a concurrent
    host unfreeze without the editor seeing any failure indication.
    """
    pre_cas = {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}
    filters = {"pk": match.pk, "version": submitted_version}
    if extra_filters:
        filters.update(extra_filters)
    with transaction.atomic():
        # Stage SFU: serialise with unfreeze / fixture-generation which
        # can delete or rewrite matches on this stage. Without this,
        # a concurrent unfreeze POST can wipe the row between the CAS
        # and the editor's "Saved" response, producing silent data
        # loss. On SQLite select_for_update is a no-op; the race is
        # only fully guarded on PostgreSQL (production).
        Stage.objects.select_for_update().filter(pk=match.stage_id).get()
        updated = Match.objects.filter(**filters).update(**payload)
        if updated != 1:
            return False
        match.refresh_from_db()
        # version + updated_at always differ post-CAS so the diff is never
        # empty; auditlog-default force_log is not needed.
        changes = {
            f: [str(pre_cas[f]), str(getattr(match, f))]
            for f in MATCH_RESULT_AUDIT_FIELDS
            if pre_cas[f] != getattr(match, f)
        }
        LogEntry.objects.log_create(
            match,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes=changes,
        )
    return True


def coerce_nonneg_int(value, field, errors):
    """Parse a non-negative int; on failure record a field error and return None.

    Stricter than ``int(value)``: rejects bools (Python int subclass), floats,
    scientific-notation strings, leading-sign strings, and anything that would
    silently truncate or overflow. Mirrors what Django's IntegerField+MinValue
    would do via the form, since this code path is form-free.
    """
    if value is None or value == "":
        errors[field] = ["required"]
        return None
    if isinstance(value, bool):
        errors[field] = ["must be a non-negative integer"]
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and value.isdecimal():
        n = int(value)
    else:
        errors[field] = ["must be a non-negative integer"]
        return None
    if n < 0 or n > MAX_INT4:
        errors[field] = ["must be a non-negative integer in range"]
        return None
    return n
