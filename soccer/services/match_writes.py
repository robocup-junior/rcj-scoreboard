"""Primitives shared by every match-result write path (edit form, grid, referee API, reopen)."""

from __future__ import annotations

import copy
import datetime
import json
import logging

from auditlog.diff import model_instance_diff
from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.utils import timezone
from prometheus_client import Counter

from core.activity.audit import log_change
from core.archive import TournamentArchived, lock_tournament
from core.models import Stage
from soccer.fixtures import resolve_downstream_placeholders
from soccer.models import KeptResult, Match
from soccer.services import live_push

logger = logging.getLogger(__name__)
MATCH_WRITES = Counter("rcj_match_writes_total", "Committed soccer result writes and reopens.")

# Snapshotted around every CAS write: ``update()`` skips the auditlog signal.
MATCH_RESULT_AUDIT_FIELDS = (
    "status",
    "home_goals",
    "away_goals",
    "home_points",
    "away_points",
    "comment",
    "comment_about_home",
    "comment_about_away",
    "home_confirmed",
    "away_confirmed",
    "reported_by_id",
    "reported_at",
    "device_submitted_at",
    # Not ``version``: Match is audit-registered with exclude_fields=["version"].
    "updated_at",
)

# PostgreSQL int4 upper bound: larger binds fail at the driver, so clamp before any query.
MAX_INT4 = 2_147_483_647

# CAS guard for the grid and the referee API, which may only complete a playable match.
SCHEDULED_WITH_TEAMS = {
    "status": Match.Status.SCHEDULED,
    "home_team__isnull": False,
    "away_team__isnull": False,
}


def resolve_downstream_placeholders_best_effort(
    match, *, actor, expected_feeder_version: int, unlocked: list | None = None
) -> bool:
    """Propagate a committed result to dependent bracket rows.

    False on an exception, or when the tournament was archived after the feeder write
    committed: the dependent rows are then left as they are (#213).
    ``unlocked``, if given, receives the codes of matches the write made playable (both teams
    now set); it stays empty when propagation fails or rolls back.
    """
    placed_codes: list[str] = []
    try:
        with transaction.atomic():
            # Tournament before match rows, the order every referee assignment write takes:
            # propagation may unassign a referee whose conflict a filled slot reveals.
            try:
                lock_tournament(match.stage.league.tournament_id)
            except TournamentArchived:
                logger.warning(
                    "Tournament archived before propagation from feeder %s; skipped.",
                    match.code,
                )
                return False
            try:
                fresh = Match.objects.select_for_update().get(pk=match.pk)
            except Match.DoesNotExist:
                logger.exception("Feeder match pk=%s disappeared before propagation.", match.pk)
                return False
            # A newer write already owns the downstream state; skipping is not a failure.
            if fresh.version != expected_feeder_version:
                logger.info(
                    "Feeder match %s version moved %s→%s; skipping propagation.",
                    match.code,
                    expected_feeder_version,
                    fresh.version,
                )
                return True
            resolve_downstream_placeholders(fresh, actor=actor, unlocked=placed_codes)
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for feeder %s; feeder write stood.",
            match.code,
        )
        return False
    if unlocked is not None:
        unlocked.extend(placed_codes)
    return True


def shadow_validate_match_payload(match, payload):
    """``Match._validation_errors()`` for ``payload`` applied to a copy of ``match``.

    ``update()`` bypasses ``save()``; the caller's instance stays untouched for the audit diff.
    """
    shadow = copy.copy(match)
    for key, value in payload.items():
        if key != "version":
            setattr(shadow, key, value)
    return shadow._validation_errors()


def snapshot(match):
    return {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}


def log_result_change(match, before, actor, *, additional_data=None):
    """Audit the result change and count it once the outer transaction commits."""
    transaction.on_commit(MATCH_WRITES.inc)
    # The same diff auditlog's signal would write (field names, ``None`` and datetimes as
    # elsewhere in the log), so result entries read like every other entry.
    was = copy.copy(match)
    for name, value in before.items():
        setattr(was, name, value)
    changes = (
        model_instance_diff(
            was,
            match,
            fields_to_check=[
                match._meta.get_field(name).name for name in MATCH_RESULT_AUDIT_FIELDS
            ],
        )
        or {}
    )
    log_change(
        match,
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes=changes,
        extra=additional_data,
    )


def commit_match_result_cas(
    *, match, payload, submitted_version, actor, extra_filters=None, audit_extra=None
):
    """``UPDATE ... WHERE pk AND version``; on success refresh ``match``, audit, return True.

    Raises ``core.archive.TournamentArchived`` when the tournament, read under its row
    lock, is archived: the view's dispatch check ran before that lock (#213).
    Markers for the log entry come from the caller's ``core.activity.audit.audit_context``.
    """
    before = snapshot(match)
    filters = {"pk": match.pk, "version": submitted_version, **(extra_filters or {})}
    with transaction.atomic():
        lock_tournament(match.stage.league.tournament_id)
        # Same lock as stage-level destructive operations (unfreeze, fixture generation),
        # so they cannot wipe the row between the CAS and the "Saved" response.
        Stage.objects.select_for_update().filter(pk=match.stage_id).get()
        if Match.objects.filter(**filters).update(**payload) != 1:
            return False
        match.refresh_from_db()
        log_result_change(match, before, actor, additional_data=audit_extra)
        _settle_kept_results(match)
        live_push.push(match.pk)
    return True


def _settle_kept_results(match) -> None:
    """The match now has the result of a refused one that waited for the committee: nothing is
    left to decide (``soccer.services.kept_results``). The caller holds the tournament's lock."""
    # Here, not at the top: ``kept_results`` imports this module.
    from soccer.services.kept_results import is_saved

    if match.status != Match.Status.COMPLETED:
        return
    state = KeptResult.State
    for kept in match.kept_results.filter(state=state.WAITING):
        if is_saved(match, kept):
            kept.state = state.SAME
            kept.save(update_fields=["state"])


def cleared_payload(status=Match.Status.SCHEDULED, **overrides):
    """CAS payload moving to ``status`` with every result field (and confirmation) cleared."""
    return {
        "status": status,
        "home_goals": None,
        "away_goals": None,
        "home_points": None,
        "away_points": None,
        "comment": "",
        "comment_about_home": False,
        "comment_about_away": False,
        "home_confirmed": False,
        "away_confirmed": False,
        "reported_by": None,
        "reported_at": None,
        "device_submitted_at": None,
        "version": F("version") + 1,
        "updated_at": timezone.now(),
        **overrides,
    }


def comment_marks(match, comment, team_ids) -> dict:
    """Payload fields marking which of the match's teams ``comment`` is about (#141). Ids of
    other teams are ignored; an empty comment marks no team."""
    ids = set(team_ids) if (comment or "").strip() else set()
    return {
        "comment_about_home": match.home_team_id is not None and match.home_team_id in ids,
        "comment_about_away": match.away_team_id is not None and match.away_team_id in ids,
    }


def completion_payload(
    match,
    home_goals,
    away_goals,
    comment,
    reporter,
    *,
    comment_teams=(),
    home_confirmed=False,
    away_confirmed=False,
    home_points=None,
    away_points=None,
    device_submitted_at=None,
):
    """CAS payload completing ``match`` with a score.

    Points follow the league's scheme from the ACTUAL goals unless both are given (a result
    awarded by hand; ``result_warnings`` asks for a confirmation when they disagree, #433).
    """
    if home_points is None or away_points is None:
        home_points, away_points = Match.auto_points_for(
            home_goals, away_goals, match.stage.league.scoring()
        )
    payload = cleared_payload(
        Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        home_points=home_points,
        away_points=away_points,
        comment=comment,
        home_confirmed=home_confirmed,
        away_confirmed=away_confirmed,
        reported_by=reporter,
        device_submitted_at=device_submitted_at,
        **comment_marks(match, comment, comment_teams),
    )
    payload["reported_at"] = payload["updated_at"]
    return payload


def current_state(match):
    """The row fields a 409 body reports back so the client can reconcile."""
    return {
        "status": match.status,
        "home_goals": match.home_goals,
        "away_goals": match.away_goals,
        "version": match.version,
    }


def invalid_response(errors):
    return JsonResponse({"ok": False, "reason": "invalid", "errors": errors}, status=422)


def result_body(match, propagation_failed, *, confirmations=False):
    """The 200 body of a JSON result submit (the referee API also echoes confirmations)."""
    body = {
        "ok": True,
        "code": match.code,
        "home_goals": match.home_goals,
        "away_goals": match.away_goals,
        "home_points": match.home_points,
        "away_points": match.away_points,
    }
    if confirmations:
        body.update(home_confirmed=match.home_confirmed, away_confirmed=match.away_confirmed)
    body.update(version=match.version, propagation_failed=propagation_failed)
    return body


def coerce_nonneg_int(value, field, errors):
    """A non-negative int4, else None with a field error; rejects bools, floats and signs."""
    if value is None or value == "":
        errors[field] = ["required"]
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and value.isdecimal():
        number = int(value)
    else:
        errors[field] = ["must be a non-negative integer"]
        return None
    if not 0 <= number <= MAX_INT4:
        errors[field] = ["must be a non-negative integer in range"]
        return None
    return number


def parse_version(post) -> int | None:
    """The optimistic-lock ``version`` off a form POST; None for garbage or out-of-range."""
    try:
        value = int(post.get("version", ""))
    except TypeError, ValueError:
        return None
    return value if 0 <= value <= MAX_INT4 else None


def parse_json_body(request):
    """A JSON (or form-encoded) POST as a mapping; None when malformed."""
    if request.content_type != "application/json":
        return request.POST
    try:
        raw = json.loads(request.body.decode("utf-8") or "{}")
    except ValueError, RecursionError:  # ValueError covers bad UTF-8 as well as bad JSON
        return None
    return raw if isinstance(raw, dict) else None


def parse_score_fields(body, errors):
    """``(home_goals, away_goals, version, comment)``, filling ``errors``.

    Only a missing/``None`` comment becomes ``""``; a falsy non-string is an error.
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


def parse_device_time(raw):
    """The submitting device's clock as an aware UTC datetime, or None.

    Optional and advisory: a missing, non-string, naive (no offset) or unparseable value is
    ignored, never an error. ISO-8601 with an offset, e.g. ``2026-11-03T14:05:09+01:00`` or ``...Z``.
    """
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 64:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(raw.strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        parsed = parsed.astimezone(datetime.UTC)
    except ValueError, OverflowError:
        return None
    # Year 1 or 9999 would break every page that shows the time in the tournament's zone.
    return parsed if 2000 <= parsed.year < 2100 else None


def parse_optional_points(body, errors):
    """``(home_points, away_points)``: both absent -> ``(None, None)``; one alone is an error."""
    raw = [body.get("home_points"), body.get("away_points")]
    if all(v in (None, "") for v in raw):
        return None, None
    if any(v in (None, "") for v in raw):
        errors["__all__"] = ["home_points and away_points must be given together"]
        return None, None
    home = coerce_nonneg_int(raw[0], "home_points", errors)
    away = coerce_nonneg_int(raw[1], "away_points", errors)
    return home, away


def parse_confirmed(body) -> list[str]:
    """Warning codes the caller says it confirmed (``confirm`` list, or comma-separated)."""
    raw = body.get("confirm") if hasattr(body, "get") else None
    if isinstance(raw, str):
        raw = raw.split(",")
    if hasattr(body, "getlist") and not isinstance(raw, list):
        raw = body.getlist("confirm")
    if not isinstance(raw, list):
        return []
    return [c.strip() for c in raw if isinstance(c, str) and c.strip()]


def confirmation_audit(codes):
    """The audit-log extra recording which warnings the user explicitly confirmed."""
    return {"confirmed_warnings": sorted(codes)} if codes else None
