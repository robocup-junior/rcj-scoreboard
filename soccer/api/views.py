"""JSON views for the referee result API (token-authenticated)."""

import hashlib
import json
import logging
import re

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_ratelimit.decorators import ratelimit

from soccer.inspection import (
    MAC_PATTERN,
    normalize_mac,
    team_inspection_notes,
    team_inspection_robots,
    team_inspection_status,
    tournament_today,
)
from soccer.models import Match, MatchCapabilityToken, Module, ResultSubmission, Robot
from soccer.scheduling import effective_match_duration
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.views import (
    _coerce_nonneg_int,
    commit_match_result_cas,
    shadow_validate_match_payload,
)

from .auth import authenticate_capability_token

logger = logging.getLogger(__name__)

_STALE_RETRY_BOOKKEEPING_FIELDS = frozenset({"external_ref", "updated_at", "version"})


def _scheduled_stale_retry_safe(match, submitted_version):
    """Whether a stale scheduled-row result retry can safely bypass version.

    Temporary CatiGoal hotfix gate (#147/#148): only tolerate drift when
    intervening audited updates changed bookkeeping fields. If CatiGoal (or
    any other save path) changed fixture identity such as home/away teams,
    keep the optimistic-lock conflict.
    """
    entries = LogEntry.objects.filter(
        content_type__app_label="soccer",
        content_type__model="match",
        object_pk=str(match.pk),
        action=LogEntry.Action.UPDATE,
    ).order_by("-timestamp", "-id")
    for entry in entries:
        changes = entry.changes_dict
        version_change = changes.get("version")
        if not version_change or len(version_change) != 2:
            continue
        try:
            new_version = int(version_change[1])
        # Two separate except clauses, not ``except (TypeError,
        # ValueError):`` — ruff 0.15 reformats the tuple form to the
        # parenless Py2-looking ``except TypeError, ValueError:`` on
        # Python 3.14, which is semantically equivalent but reads as
        # a style bug. Split clauses survive the formatter.
        except TypeError:
            continue
        except ValueError:
            continue
        if new_version <= submitted_version:
            break
        if set(changes) - _STALE_RETRY_BOOKKEEPING_FIELDS:
            return False
    return True


def _request_hash(
    home,
    away,
    comment,
    home_confirmed=False,
    away_confirmed=False,
    actual_modules_present=False,
    actual_modules=None,
):
    payload = {
        "home_goals": home,
        "away_goals": away,
        "comment": comment,
        "home_confirmed": home_confirmed,
        "away_confirmed": away_confirmed,
    }
    if actual_modules_present:
        payload["actual_modules"] = actual_modules or {"home": [], "away": []}
    blob = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _legacy_request_hash(home, away, comment):
    """The pre-confirmation-fields hash shape (home, away, comment only).

    Kept so a same-key replay of a ``ResultSubmission`` written *before*
    confirmations existed still matches across the upgrade — see
    :func:`_is_replay`. New rows always store :func:`_request_hash`.
    """
    blob = json.dumps({"home_goals": home, "away_goals": away, "comment": comment}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


_MISSING = object()

_MAX_ACTUAL_MODULE_ROWS_PER_SIDE = 32


def _normalize_reported_mac(reported_mac):
    if not isinstance(reported_mac, str):
        raise ValidationError("Enter a valid MAC address.")
    normalized = normalize_mac(reported_mac)
    if re.fullmatch(MAC_PATTERN, normalized) is None:
        raise ValidationError("Enter a valid MAC address.")
    return normalized


def _parse_actual_modules(value, logger_context=None):
    """Tolerantly parse PR #91 actual_modules.

    Returns (present, rows). Malformed module data is skipped rather than
    rejected so a client bug cannot make the referee app drop a valid score.
    """
    if value is _MISSING:
        return False, {"home": [], "away": []}
    if not isinstance(value, dict):
        logger.info(
            "actual_modules reconciliation skipped",
            extra={**(logger_context or {}), "reason": "skipped_malformed_report"},
        )
        return True, {"home": [], "away": []}

    parsed = {"home": [], "away": []}
    for side in ("home", "away"):
        rows = value.get(side, [])
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            logger.info(
                "actual_modules reconciliation skipped",
                extra={**(logger_context or {}), "reason": "skipped_malformed_side", "side": side},
            )
            continue
        if len(rows) > _MAX_ACTUAL_MODULE_ROWS_PER_SIDE:
            logger.info(
                "actual_modules reconciliation skipped",
                extra={
                    **(logger_context or {}),
                    "reason": "skipped_too_many_rows",
                    "side": side,
                    "row_count": len(rows),
                    "row_limit": _MAX_ACTUAL_MODULE_ROWS_PER_SIDE,
                },
            )
            rows = rows[:_MAX_ACTUAL_MODULE_ROWS_PER_SIDE]
        for row in rows:
            if not isinstance(row, dict):
                logger.info(
                    "actual_modules reconciliation skipped",
                    extra={
                        **(logger_context or {}),
                        "reason": "skipped_malformed_row",
                        "side": side,
                    },
                )
                continue
            robot = row.get("robot")
            mac = row.get("mac")
            connected = row.get("connected")
            if not isinstance(robot, int) or isinstance(robot, bool):
                logger.info(
                    "actual_modules reconciliation skipped",
                    extra={
                        **(logger_context or {}),
                        "reason": "skipped_malformed_row",
                        "side": side,
                    },
                )
                continue
            if not isinstance(mac, str) or not isinstance(connected, bool):
                logger.info(
                    "actual_modules reconciliation skipped",
                    extra={
                        **(logger_context or {}),
                        "reason": "skipped_malformed_row",
                        "side": side,
                        "robot": robot,
                    },
                )
                continue
            clean_mac = mac.strip()
            if clean_mac:
                try:
                    clean_mac = _normalize_reported_mac(clean_mac)
                except ValidationError:
                    # Keep the row so reconciliation can log skipped_invalid_mac
                    # with match/team context later.
                    clean_mac = mac.strip()
            parsed[side].append({"robot": robot, "mac": clean_mac, "connected": connected})
    return True, parsed


def _is_replay(prior, req_hash, legacy_hash, confirmations_absent):
    """Whether ``prior`` is a same-payload replay of the current request.

    A direct hash match is a replay. As back-compat, a row written before
    the confirmation fields existed (hashed over goals + comment only) is
    also a replay — but ONLY when the retry carries no confirmation info
    (both flags absent/False), so a genuinely new confirmation can never be
    swallowed as an old confirmation-free submission.
    """
    if prior.request_hash == req_hash:
        return True
    return confirmations_absent and prior.request_hash == legacy_hash


def _is_compatible_replay(
    prior,
    req_hash,
    legacy_hash,
    confirmations_absent,
    actual_modules_present,
    req_hash_without_actual_modules,
):
    """Whether a stored submission is compatible with the current request.

    Includes the historical replay shapes accepted by the top-of-handler
    idempotency check, plus the app-first window where old server code stored
    a confirmation-aware hash that ignored an already-present actual_modules
    key.
    """
    if _is_replay(prior, req_hash, legacy_hash, confirmations_absent):
        return True
    return actual_modules_present and prior.request_hash == req_hash_without_actual_modules


def _team_module_macs(team):
    """Per-side comm-module MACs, indexed by robot number (see issue #70).

    Element ``i`` is the MAC of fielded robot ``i + 1``'s communication module,
    or ``""`` when that robot has none. Emitting a slot per fielded robot (not a
    dense list of only-assigned MACs) keeps the array position aligned to the
    robot number, so the referee app drops each MAC onto the right fixed slot
    (A1..A5 / B1..B5) even when an earlier robot is unregistered.

    Scoped to *fielded* robots (``number <= robots_per_team``) and
    ``module_type == "comm"``: surplus robots left behind by a lowered
    ``robots_per_team`` (see :func:`soccer.inspection.ensure_robots`) and
    non-comm (e.g. motor) modules must never be BLE-paired. A robot's module
    always shares the robot's tournament (enforced by ``Module.clean``), so
    filtering on ``robot__team`` needs no extra tournament scope.

    Returns ``[]`` for an unresolved placeholder side (``team is None``) or a
    league with no inspection profile (no fielded robots).
    """
    if team is None:
        return []
    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return []
    by_robot = {}
    for mac, number in (
        Module.objects.filter(
            robot__team=team,
            module_type="comm",
            robot__number__lte=profile.robots_per_team,
        )
        .order_by("robot__number", "mac_address")
        .values_list("mac_address", "robot__number")
    ):
        # A robot may hold several comm modules; the lowest MAC wins its slot.
        by_robot.setdefault(number, mac)
    return [by_robot.get(n, "") for n in range(1, profile.robots_per_team + 1)]


def _log_reconciliation(
    reason, match, side, team=None, robot=None, old_mac=None, new_mac=None, connected=None
):
    logger.info(
        "actual_modules reconciliation %s",
        reason,
        extra={
            "reason": reason,
            "match_id": match.pk,
            "match_code": match.code,
            "side": side,
            "team_id": getattr(team, "pk", None),
            "robot": robot,
            "old_mac": old_mac,
            "new_mac": new_mac,
            "connected": connected,
        },
    )


def _other_module_uses_mac(module, reported_mac):
    return (
        Module.objects.filter(
            tournament=module.tournament,
            mac_address=reported_mac,
        )
        .exclude(pk=module.pk)
        .exists()
    )


def _has_later_team_submission(team, current_match):
    team_filter = Q(token__match__home_team=team) | Q(token__match__away_team=team)
    other_match_filter = ~Q(token__match=current_match)
    if current_match.scheduled_start is not None:
        later_filter = Q(token__match__scheduled_start__gt=current_match.scheduled_start)
        later_filter |= Q(
            token__match__scheduled_start__isnull=True,
            token__match__stage__order__gt=current_match.stage.order,
        )
        later_filter |= Q(
            token__match__scheduled_start__isnull=True,
            token__match__stage=current_match.stage,
            token__match__sequence__gt=current_match.sequence,
        )
        later_filter |= Q(
            token__match__scheduled_start__isnull=True,
            token__match__stage=current_match.stage,
            token__match__sequence=current_match.sequence,
            token__match__pk__gt=current_match.pk,
        )
    else:
        later_filter = Q(token__match__stage__order__gt=current_match.stage.order)
        later_filter |= Q(
            token__match__stage=current_match.stage,
            token__match__sequence__gt=current_match.sequence,
        )
        later_filter |= Q(
            token__match__stage=current_match.stage,
            token__match__sequence=current_match.sequence,
            token__match__pk__gt=current_match.pk,
        )
    return ResultSubmission.objects.filter(team_filter & other_match_filter & later_filter).exists()


def _reconcile_actual_modules(match, submission, actual_modules):
    sides = (
        ("home", match.home_team if match.home_team_id else None, actual_modules.get("home", [])),
        ("away", match.away_team if match.away_team_id else None, actual_modules.get("away", [])),
    )
    for side, team, rows in sides:
        _reconcile_side_modules(match, submission, side, team, rows)


def _try_reconcile_actual_modules(match, submission, actual_modules):
    try:
        _reconcile_actual_modules(match, submission, actual_modules)
    except Exception:
        logger.exception(
            "actual_modules reconciliation failed",
            extra={
                "reason": "skipped_reconciliation_exception",
                "match_id": match.pk,
                "match_code": match.code,
                "submission_id": submission.pk,
            },
        )


def _reconcile_side_modules(match, submission, side, team, rows):
    if not rows:
        return
    if team is None:
        for row in rows:
            _log_reconciliation(
                "skipped_missing_team",
                match,
                side,
                robot=row.get("robot"),
                new_mac=row.get("mac"),
                connected=row.get("connected"),
            )
        return
    if _has_later_team_submission(team, match):
        for row in rows:
            _log_reconciliation(
                "skipped_stale_report",
                match,
                side,
                team=team,
                robot=row.get("robot"),
                new_mac=row.get("mac"),
                connected=row.get("connected"),
            )
        return
    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        for row in rows:
            _log_reconciliation(
                "skipped_no_profile",
                match,
                side,
                team=team,
                robot=row.get("robot"),
                new_mac=row.get("mac"),
                connected=row.get("connected"),
            )
        return
    for row in rows:
        robot_number = row["robot"]
        reported_mac = row["mac"]
        connected = row["connected"]
        if robot_number < 1 or robot_number > profile.robots_per_team:
            _log_reconciliation(
                "skipped_unfielded_robot",
                match,
                side,
                team,
                robot_number,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        robot = Robot.objects.filter(team=team, number=robot_number).first()
        if robot is None:
            _log_reconciliation(
                "skipped_missing_robot",
                match,
                side,
                team,
                robot_number,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        if not reported_mac:
            _log_reconciliation(
                "skipped_empty_mac",
                match,
                side,
                team,
                robot_number,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        try:
            reported_mac = _normalize_reported_mac(reported_mac)
        except ValidationError:
            _log_reconciliation(
                "skipped_invalid_mac",
                match,
                side,
                team,
                robot_number,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        modules = list(Module.objects.filter(robot=robot, module_type="comm").order_by("pk"))
        if len(modules) == 0:
            _log_reconciliation(
                "skipped_no_module",
                match,
                side,
                team,
                robot_number,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        if len(modules) > 1:
            _log_reconciliation(
                "skipped_ambiguous_module",
                match,
                side,
                team,
                robot_number,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        module = modules[0]
        old_mac = module.mac_address
        if old_mac == reported_mac:
            _log_reconciliation(
                "skipped_unchanged",
                match,
                side,
                team,
                robot_number,
                old_mac=old_mac,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        if _other_module_uses_mac(module, reported_mac):
            _log_reconciliation(
                "skipped_duplicate_mac",
                match,
                side,
                team,
                robot_number,
                old_mac=old_mac,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        module.mac_address = reported_mac
        try:
            module.save(update_fields=["mac_address", "updated_at"])
        except IntegrityError:
            _log_reconciliation(
                "skipped_save_error",
                match,
                side,
                team,
                robot_number,
                old_mac=old_mac,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        except ValidationError:
            _log_reconciliation(
                "skipped_save_error",
                match,
                side,
                team,
                robot_number,
                old_mac=old_mac,
                new_mac=reported_mac,
                connected=connected,
            )
            continue
        _log_reconciliation(
            "applied",
            match,
            side,
            team,
            robot_number,
            old_mac=old_mac,
            new_mac=reported_mac,
            connected=connected,
        )


def _team_inspection_status(team, date):
    """Soft inspection status for ``team``'s fielded robots on ``date`` (#112).

    Passes through :func:`soccer.inspection.team_inspection_status`, one of:

      ``"ok"``      — every fielded robot has a PASS/CONDITIONAL record today
      ``"failed"``  — all fielded robots inspected today, at least one FAIL
      ``"missing"`` — no profile/robots, or a fielded robot lacks a record

    An unresolved placeholder side (``team is None``) has no robots to inspect,
    so it reports ``"missing"`` like any uninspected team — the key is always a
    string, so the referee app parses it unconditionally (``home_team`` is the
    field to test for an unfilled side).
    """
    if team is None:
        return "missing"
    return team_inspection_status(team, date)


def _team_inspection_notes(team, date):
    """Inspection note text for ``team``'s fielded robots on ``date`` (#112).

    Passes through :func:`soccer.inspection.team_inspection_notes`; each entry is
    ``{"robot": <number>, "note": <text>}`` for a fielded robot with a non-empty
    note today. An unresolved placeholder side (``team is None``) has no robots,
    so it reports ``[]`` — the key is always a list, so the referee app parses it
    unconditionally.
    """
    if team is None:
        return []
    return team_inspection_notes(team, date)


def _team_inspection_robots(team, date):
    """Per-robot inspection status + note for ``team``'s fielded robots (#112).

    Passes through :func:`soccer.inspection.team_inspection_robots`; each entry is
    ``{"robot": <number>, "status": "ok"|"failed"|"missing", "note": <text>}`` for
    a fielded robot, ordered by number. An unresolved placeholder side
    (``team is None``) has no robots, so it reports ``[]`` — the key is always a
    list, so the referee app parses it unconditionally.
    """
    if team is None:
        return []
    return team_inspection_robots(team, date)


def _match_payload(match):
    tournament = match.stage.league.tournament
    # "Current competition day" = today in the tournament's timezone, matching
    # the inspection dashboard (soccer.inspection_views), so the status tracks
    # the day the referee is actually running the match.
    today = tournament_today(tournament)
    return {
        "match_code": match.code,
        "home_team": match.home_team.name if match.home_team_id else None,
        "away_team": match.away_team.name if match.away_team_id else None,
        "home_module_macs": _team_module_macs(match.home_team if match.home_team_id else None),
        "away_module_macs": _team_module_macs(match.away_team if match.away_team_id else None),
        "home_inspection_status": _team_inspection_status(
            match.home_team if match.home_team_id else None, today
        ),
        "away_inspection_status": _team_inspection_status(
            match.away_team if match.away_team_id else None, today
        ),
        "home_inspection_notes": _team_inspection_notes(
            match.home_team if match.home_team_id else None, today
        ),
        "away_inspection_notes": _team_inspection_notes(
            match.away_team if match.away_team_id else None, today
        ),
        "home_inspection_robots": _team_inspection_robots(
            match.home_team if match.home_team_id else None, today
        ),
        "away_inspection_robots": _team_inspection_robots(
            match.away_team if match.away_team_id else None, today
        ),
        "venue": match.venue.short_name if match.venue_id else None,
        "scheduled_start": match.scheduled_start.isoformat() if match.scheduled_start else None,
        "duration_seconds": int(effective_match_duration(match).total_seconds()),
        "timezone": tournament.timezone,
        "version": match.version,
        "status": match.status,
    }


@method_decorator(csrf_exempt, name="dispatch")
class MatchDetailAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="GET", block=False))
    def get(self, request):
        if getattr(request, "limited", False):
            return JsonResponse({"ok": False, "reason": "rate_limited"}, status=429)
        token = authenticate_capability_token(request)
        if token is None:
            return JsonResponse({"ok": False, "reason": "unauthorized"}, status=401)
        return JsonResponse({"ok": True, **_match_payload(token.match)}, status=200)


@method_decorator(csrf_exempt, name="dispatch")
class MatchResultAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="POST", block=False))
    def post(self, request):
        if getattr(request, "limited", False):
            return JsonResponse({"ok": False, "reason": "rate_limited"}, status=429)
        token = authenticate_capability_token(request)
        if token is None:
            return JsonResponse({"ok": False, "reason": "unauthorized"}, status=401)

        body = self._parse_body(request)
        if body is None:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": {"__all__": ["malformed body"]}},
                status=422,
            )

        errors = {}
        home = _coerce_nonneg_int(body.get("home_goals"), "home_goals", errors)
        away = _coerce_nonneg_int(body.get("away_goals"), "away_goals", errors)
        version = _coerce_nonneg_int(body.get("version"), "version", errors)
        idem = body.get("idempotency_key")
        if not isinstance(idem, str) or not idem.strip():
            errors["idempotency_key"] = ["required"]
        # Only missing/None becomes "". A falsey non-string (False, 0, [], {})
        # must be rejected, not coerced via `... or ""`, so a malformed payload
        # cannot commit as an empty comment. Mirrors MatchResultJSONView.
        comment = body.get("comment", "")
        if comment is None:
            comment = ""
        elif not isinstance(comment, str):
            errors["comment"] = ["must be a string"]
        elif "\x00" in comment:
            errors["comment"] = ["must not contain NUL bytes"]
        # Per-team confirmations are optional and strictly boolean. Absent/None
        # -> False; a non-bool (incl. 0/1/"true"/[]) is rejected, not coerced,
        # mirroring the strictness applied to `comment`. `isinstance(x, bool)`
        # also rejects ints, so JSON true/false is the only accepted form.
        home_confirmed = self._parse_confirmation(
            body.get("home_confirmed"), "home_confirmed", errors
        )
        away_confirmed = self._parse_confirmation(
            body.get("away_confirmed"), "away_confirmed", errors
        )
        actual_modules_present, actual_modules = _parse_actual_modules(
            body.get("actual_modules", _MISSING)
        )
        if errors:
            return JsonResponse({"ok": False, "reason": "invalid", "errors": errors}, status=422)

        idem = idem.strip()[:128]
        comment = comment.strip()[:2000]
        req_hash = _request_hash(
            home,
            away,
            comment,
            home_confirmed,
            away_confirmed,
            actual_modules_present=actual_modules_present,
            actual_modules=actual_modules,
        )
        req_hash_without_actual_modules = _request_hash(
            home,
            away,
            comment,
            home_confirmed,
            away_confirmed,
        )
        legacy_hash = _legacy_request_hash(home, away, comment)
        confirmations_absent = not (home_confirmed or away_confirmed)
        prior = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
        if prior is not None:
            if not _is_compatible_replay(
                prior,
                req_hash,
                legacy_hash,
                confirmations_absent,
                actual_modules_present,
                req_hash_without_actual_modules,
            ):
                return JsonResponse({"ok": False, "reason": "idempotency_key_reused"}, status=409)
            return JsonResponse(prior.response_body, status=prior.response_status)

        # Same-key replays were returned above; anything past here is NEW work, so
        # a spent (consumed) token must be refused BEFORE the CAS. Otherwise, if a
        # Host reopened the match to SCHEDULED, a consumed token with a fresh
        # idempotency_key and the reopened version would win the CAS and overwrite
        # the row (+ write an audit entry) before _record noticed it was spent.
        # Re-read consumed_at so a concurrent finalize since auth is reflected.
        token.refresh_from_db(fields=["consumed_at"])
        if token.consumed_at is not None:
            current = Match.objects.get(pk=token.match_id)
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "consumed",
                    "current": {
                        "status": current.status,
                        "home_goals": current.home_goals,
                        "away_goals": current.away_goals,
                        "version": current.version,
                    },
                },
                status=409,
            )

        match = token.match
        # Per-league scoring scheme (#102), inheriting the tournament's default.
        hp, ap = Match.auto_points_for(home, away, match.stage.league.scoring())
        payload = {
            "status": Match.Status.COMPLETED,
            "home_goals": home,
            "away_goals": away,
            "home_points": hp,
            "away_points": ap,
            "comment": comment,
            "home_confirmed": home_confirmed,
            "away_confirmed": away_confirmed,
            "reported_by": token.created_by,
            "reported_at": timezone.now(),
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }

        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "invalid",
                    "errors": {k: list(v) for k, v in model_errors.items()},
                },
                status=422,
            )

        committed = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=version,
            actor=token.created_by,
            extra_filters={
                "status": Match.Status.SCHEDULED,
                "home_team__isnull": False,
                "away_team__isnull": False,
            },
        )
        if committed:
            propagation_failed = not resolve_downstream_placeholders_best_effort(
                match, actor=token.created_by, expected_feeder_version=match.version
            )
            out = self._success_body(match, propagation_failed)
            recorded = self._record(token, idem, req_hash, 200, out)
            if recorded is not None:
                if not _is_compatible_replay(
                    recorded[2],
                    req_hash,
                    legacy_hash,
                    confirmations_absent,
                    actual_modules_present,
                    req_hash_without_actual_modules,
                ):
                    return JsonResponse(
                        {"ok": False, "reason": "idempotency_key_reused"}, status=409
                    )
                if actual_modules_present:
                    _try_reconcile_actual_modules(match, recorded[2], actual_modules)
                return JsonResponse(recorded[1], status=recorded[0])
            # Vanishingly rare: a concurrent finalize consumed the token first.
            # Fall through to the shared classification below.

        else:
            # CAS miss. Re-check the idempotency table: a concurrent same-key
            # request may have won the CAS and recorded between our top-of-handler
            # lookup and here. Repeat the SAME replay check as that lookup so a
            # same-key/different-payload request still gets 409 reuse, not a 200.
            prior = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
            if prior is not None:
                if not _is_compatible_replay(
                    prior,
                    req_hash,
                    legacy_hash,
                    confirmations_absent,
                    actual_modules_present,
                    req_hash_without_actual_modules,
                ):
                    return JsonResponse(
                        {"ok": False, "reason": "idempotency_key_reused"}, status=409
                    )
                return JsonResponse(prior.response_body, status=prior.response_status)

            # Temporary CatiGoal hotfix (#147): a refresh can bump Match.version
            # while leaving the row scheduled. Accept that stale result only
            # when intervening audited changes are bookkeeping-only; remove or
            # replace this tolerance in #148.
            current = Match.objects.get(pk=match.pk)
            if (
                current.status == Match.Status.SCHEDULED
                and current.version != version
                and _scheduled_stale_retry_safe(current, version)
            ):
                committed = commit_match_result_cas(
                    match=current,
                    payload=payload,
                    submitted_version=current.version,
                    actor=token.created_by,
                    extra_filters={
                        "status": Match.Status.SCHEDULED,
                        "home_team__isnull": False,
                        "away_team__isnull": False,
                    },
                )
                if committed:
                    propagation_failed = not resolve_downstream_placeholders_best_effort(
                        current, actor=token.created_by, expected_feeder_version=current.version
                    )
                    out = self._success_body(current, propagation_failed)
                    recorded = self._record(token, idem, req_hash, 200, out)
                    if recorded is not None:
                        if not _is_compatible_replay(
                            recorded[2],
                            req_hash,
                            legacy_hash,
                            confirmations_absent,
                            actual_modules_present,
                            req_hash_without_actual_modules,
                        ):
                            return JsonResponse(
                                {"ok": False, "reason": "idempotency_key_reused"}, status=409
                            )
                        if actual_modules_present:
                            _try_reconcile_actual_modules(current, recorded[2], actual_modules)
                        return JsonResponse(recorded[1], status=recorded[0])
                    # Token consumed by a concurrent finalize -> shared
                    # classification below.

            current = Match.objects.get(pk=match.pk)
            # Recognize our OWN committed-but-unrecorded write (a crash between
            # the CAS commit and _record). The full field match (incl. comment,
            # the confirmation flags, AND reporter) ensures we never claim a
            # completion another user (e.g. a Host entering by hand) made, and —
            # because the flags are part of the request hash — that a same-key
            # retry with DIFFERENT confirmations is not falsely replayed as our
            # write. Single-use is enforced inside _record under a row lock, NOT
            # by the stale in-memory consumed_at. Re-run propagation too — the
            # original may have crashed after the CAS commit but before
            # propagation ran.
            if (
                current.status == Match.Status.COMPLETED
                and current.home_goals == home
                and current.away_goals == away
                and current.comment == comment
                and current.home_confirmed == home_confirmed
                and current.away_confirmed == away_confirmed
                and current.reported_by_id == token.created_by_id
                # Cheap pre-gate: skip the (idempotent) propagation work when the
                # token is already consumed — that is a different-key reuse the
                # _record lock will refuse anyway. Side effects must not precede
                # the gate. The SFU lock in _record remains the real authority.
                and MatchCapabilityToken.objects.filter(
                    pk=token.pk, consumed_at__isnull=True
                ).exists()
            ):
                propagation_failed = not resolve_downstream_placeholders_best_effort(
                    current, actor=token.created_by, expected_feeder_version=current.version
                )
                out = self._success_body(current, propagation_failed)
                recorded = self._record(token, idem, req_hash, 200, out)
                if recorded is not None:
                    if not _is_compatible_replay(
                        recorded[2],
                        req_hash,
                        legacy_hash,
                        confirmations_absent,
                        actual_modules_present,
                        req_hash_without_actual_modules,
                    ):
                        return JsonResponse(
                            {"ok": False, "reason": "idempotency_key_reused"}, status=409
                        )
                    if actual_modules_present:
                        _try_reconcile_actual_modules(current, recorded[2], actual_modules)
                    return JsonResponse(recorded[1], status=recorded[0])
                # Token consumed by a concurrent finalize -> single-use refusal.
                # Fall through to the shared classification below.

        # Shared classification for every non-success path (CAS miss with no
        # recovery, or a token consumed concurrently). Re-read the current row.
        current = Match.objects.get(pk=match.pk)
        current_state = {
            "status": current.status,
            "home_goals": current.home_goals,
            "away_goals": current.away_goals,
            "version": current.version,
        }
        if current.status != Match.Status.SCHEDULED:
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "terminal",
                    "current": {**current_state, "reported_by": current.reported_by_id},
                },
                status=409,
            )
        return JsonResponse(
            {"ok": False, "reason": "conflict", "current": current_state}, status=409
        )

    def _parse_confirmation(self, value, field, errors):
        """Coerce an optional per-team confirmation flag. Absent/None -> False;
        a non-bool records a 422 error and returns False (the value is unused
        once `errors` is non-empty)."""
        if value is None:
            return False
        if not isinstance(value, bool):
            errors[field] = ["must be a boolean"]
            return False
        return value

    def _parse_body(self, request):
        if request.content_type == "application/json":
            try:
                raw = json.loads(request.body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                return None
            return raw if isinstance(raw, dict) else None
        return request.POST

    def _success_body(self, match, propagation_failed):
        return {
            "ok": True,
            "code": match.code,
            "home_goals": match.home_goals,
            "away_goals": match.away_goals,
            "home_points": match.home_points,
            "away_points": match.away_points,
            "home_confirmed": match.home_confirmed,
            "away_confirmed": match.away_confirmed,
            "version": match.version,
            "propagation_failed": propagation_failed,
        }

    def _record(self, token, idem, req_hash, status, out):
        """Consume the token (at most once) and store the ResultSubmission,
        atomically under a token row lock so the single-use property holds under
        concurrency. Returns the stored ``(status, body, submission)`` to send,
        or ``None`` when the token was already consumed by a DIFFERENT submission
        (a single-use violation the caller turns into a terminal 409). A
        same-key replay returns the stored response and submission.

        The row lock (``select_for_update``) is the authority on ``consumed_at``,
        not the in-memory token loaded at authentication time, which a concurrent
        request may have consumed since.
        """
        try:
            with transaction.atomic():
                locked = MatchCapabilityToken.objects.select_for_update().get(pk=token.pk)
                if locked.consumed_at is not None:
                    existing = ResultSubmission.objects.filter(
                        token=token, idempotency_key=idem
                    ).first()
                    if existing is not None:
                        # Our own same-key replay — return the canonical reply.
                        return existing.response_status, existing.response_body, existing
                    # A different key on an already-consumed token: refuse.
                    return None
                locked.consumed_at = timezone.now()
                locked.save(update_fields=["consumed_at"])
                token.consumed_at = locked.consumed_at
                submission = ResultSubmission.objects.create(
                    token=token,
                    idempotency_key=idem,
                    request_hash=req_hash,
                    response_status=status,
                    response_body=out,
                )
            return status, out, submission
        except IntegrityError:
            # Belt-and-suspenders for a same-key race the lock didn't serialize
            # (e.g. SQLite): return the winner's stored response. If there is no
            # winning row, the IntegrityError was something other than the
            # (token, idempotency_key) uniqueness violation — re-raise rather
            # than mask it behind a misleading success.
            winner = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
            if winner is not None:
                return winner.response_status, winner.response_body, winner
            raise
