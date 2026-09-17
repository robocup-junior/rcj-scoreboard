"""Shared primitives for every match-result write path (edit form, grid JSON, referee API, reopen)."""

from __future__ import annotations

import copy
import json
import logging

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.models import Stage
from soccer.fixtures import resolve_downstream_placeholders
from soccer.models import Match

logger = logging.getLogger(__name__)

# Fields snapshotted around every CAS write to build the auditlog diff.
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

# PostgreSQL int4 upper bound: larger binds fail at the driver, so clamp before any query.
MAX_INT4 = 2_147_483_647


def resolve_downstream_placeholders_best_effort(
    match, *, actor, expected_feeder_version: int
) -> bool:
    """Propagate a committed result to dependent bracket rows; False only on an exception.

    Runs in its own atomic block after the caller's CAS has committed. The feeder is
    re-read under ``select_for_update`` and propagation is skipped (not failed) when
    its version has moved past ``expected_feeder_version``: a newer write already owns
    the downstream state and must not be overwritten from our stale snapshot.
    """
    try:
        with transaction.atomic():
            try:
                fresh = Match.objects.select_for_update().get(pk=match.pk)
            except Match.DoesNotExist:
                logger.exception("Feeder match pk=%s disappeared before propagation.", match.pk)
                return False
            if fresh.version != expected_feeder_version:
                logger.info(
                    "Feeder match %s version moved %s→%s after our write; "
                    "skipping propagation — the newer write owns downstream state.",
                    match.code,
                    expected_feeder_version,
                    fresh.version,
                )
                return True
            resolve_downstream_placeholders(fresh, actor=actor)
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for feeder %s; "
            "feeder write stood, dependent matches not updated.",
            match.code,
        )
        return False
    return True


def shadow_validate_match_payload(match, payload):
    """Apply ``payload`` to a copy of ``match`` and return ``Match._validation_errors()``.

    ``QuerySet.update()`` bypasses ``save()``; this restores the model invariants
    without mutating the caller's instance (which the auditlog diff still needs).
    """
    shadow = copy.copy(match)
    for key, value in payload.items():
        if key != "version":
            setattr(shadow, key, value)
    return shadow._validation_errors()


def commit_match_result_cas(*, match, payload, submitted_version, actor, extra_filters=None):
    """Optimistic-lock ``UPDATE ... WHERE pk AND version = submitted_version``.

    On success ``match`` is refreshed in place, an explicit auditlog UPDATE entry is
    written (``update()`` skips the signal) and True is returned. A miss returns False
    and leaves ``match`` untouched. ``extra_filters`` narrow the WHERE clause (e.g. the
    grid requires ``status=SCHEDULED`` and both teams resolved).
    """
    pre_cas = {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}
    filters = {"pk": match.pk, "version": submitted_version, **(extra_filters or {})}
    with transaction.atomic():
        # Serialise with stage-level destructive operations (unfreeze, fixture
        # generation) that take the same lock; otherwise a concurrent unfreeze
        # could wipe the row between the CAS and the editor's "Saved" response.
        Stage.objects.select_for_update().filter(pk=match.stage_id).get()
        if Match.objects.filter(**filters).update(**payload) != 1:
            return False
        match.refresh_from_db()
        changes = {
            f: [str(pre_cas[f]), str(getattr(match, f))]
            for f in MATCH_RESULT_AUDIT_FIELDS
            if pre_cas[f] != getattr(match, f)
        }
        LogEntry.objects.log_create(
            match, action=LogEntry.Action.UPDATE, actor=actor, changes=changes
        )
    return True


def completion_payload(
    match, home_goals, away_goals, comment, reporter, *, home_confirmed=False, away_confirmed=False
):
    """CAS payload completing ``match`` with a score; points follow the league's scheme."""
    hp, ap = Match.auto_points_for(home_goals, away_goals, match.stage.league.scoring())
    now = timezone.now()
    return {
        "status": Match.Status.COMPLETED,
        "home_goals": home_goals,
        "away_goals": away_goals,
        "home_points": hp,
        "away_points": ap,
        "comment": comment,
        "home_confirmed": home_confirmed,
        "away_confirmed": away_confirmed,
        "reported_by": reporter,
        "reported_at": now,
        "version": F("version") + 1,
        "updated_at": now,
    }


def current_state(match):
    """The row fields a 409 body reports back so the client can reconcile."""
    return {
        "status": match.status,
        "home_goals": match.home_goals,
        "away_goals": match.away_goals,
        "version": match.version,
    }


def coerce_nonneg_int(value, field, errors):
    """Parse a non-negative int4; on failure record a field error and return None.

    Stricter than ``int()``: rejects bools, floats, signs, whitespace and exponents.
    """
    if value is None or value == "":
        errors[field] = ["required"]
        return None
    if isinstance(value, int) and not isinstance(value, bool):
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


def parse_version(post) -> int | None:
    """The optimistic-lock ``version`` off a form POST; None for garbage or out-of-range."""
    try:
        value = int(post.get("version", ""))
    except TypeError, ValueError:
        return None
    return value if 0 <= value <= MAX_INT4 else None


def parse_json_body(request):
    """Decode a JSON (or form-encoded) POST into a mapping; None when malformed."""
    if request.content_type != "application/json":
        return request.POST
    try:
        raw = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return None
    return raw if isinstance(raw, dict) else None


def parse_score_fields(body, errors):
    """``(home_goals, away_goals, version, comment)`` off a result body, filling ``errors``.

    ``comment`` is optional: only ``None``/absent becomes ``""``; a falsy non-string
    (``False``, ``0``, ``[]``) is an error, never coerced.
    """
    home = coerce_nonneg_int(body.get("home_goals"), "home_goals", errors)
    away = coerce_nonneg_int(body.get("away_goals"), "away_goals", errors)
    version = coerce_nonneg_int(body.get("version"), "version", errors)
    comment = body.get("comment", "")
    if comment is None:
        comment = ""
    elif not isinstance(comment, str):
        errors["comment"] = ["must be a string"]
        comment = ""
    elif "\x00" in comment:
        errors["comment"] = ["must not contain NUL bytes"]
    return home, away, version, comment.strip()[:2000]
