"""JSON views for the referee result API (token-authenticated).

Request/response shapes and status codes are a contract with the Android referee app.
"""

import hashlib
import json
import logging
import re
from contextlib import suppress
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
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
from soccer.services.match_writes import (
    commit_match_result_cas,
    completion_payload,
    current_state,
    parse_json_body,
    parse_score_fields,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)

from .auth import authenticate_capability_token

logger = logging.getLogger(__name__)

_MISSING = object()
_MAX_ACTUAL_MODULE_ROWS_PER_SIDE = 32
_STALE_RETRY_BOOKKEEPING_FIELDS = frozenset({"external_ref", "updated_at", "version"})
_SCHEDULED_WITH_TEAMS = {
    "status": Match.Status.SCHEDULED,
    "home_team__isnull": False,
    "away_team__isnull": False,
}


def _json(status_code, **body):
    return JsonResponse(body, status=status_code)


def _invalid(errors):
    return _json(422, ok=False, reason="invalid", errors=errors)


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
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _legacy_request_hash(home, away, comment):
    """Hash shape stored before the confirmation fields existed (goals + comment only)."""
    blob = json.dumps({"home_goals": home, "away_goals": away, "comment": comment}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class _Submission:
    """A validated result body plus every hash shape a stored replay may carry."""

    home: int
    away: int
    version: int
    idem: str
    comment: str
    home_confirmed: bool
    away_confirmed: bool
    actual_modules_present: bool
    actual_modules: dict = field(default_factory=lambda: {"home": [], "away": []})

    @classmethod
    def parse(cls, body):
        """``(submission, errors)``; ``submission`` is None when ``errors`` is non-empty."""
        errors = {}
        home, away, version, comment = parse_score_fields(body, errors)
        idem = body.get("idempotency_key")
        if not isinstance(idem, str) or not idem.strip():
            errors["idempotency_key"] = ["required"]
        confirmed = {}
        for side in ("home", "away"):
            value = body.get(f"{side}_confirmed")
            if value is not None and not isinstance(value, bool):
                errors[f"{side}_confirmed"] = ["must be a boolean"]
            confirmed[side] = bool(value) if isinstance(value, bool) else False
        present, modules = _parse_actual_modules(body.get("actual_modules", _MISSING))
        if errors:
            return None, errors
        return cls(
            home=home,
            away=away,
            version=version,
            idem=idem.strip()[:128],
            comment=comment,
            home_confirmed=confirmed["home"],
            away_confirmed=confirmed["away"],
            actual_modules_present=present,
            actual_modules=modules,
        ), errors

    @property
    def request_hash(self):
        return _request_hash(
            self.home,
            self.away,
            self.comment,
            self.home_confirmed,
            self.away_confirmed,
            actual_modules_present=self.actual_modules_present,
            actual_modules=self.actual_modules,
        )

    def is_compatible_replay(self, prior):
        """Whether the stored ``prior`` submission is a same-payload replay of this request.

        Besides an exact hash match, two historical shapes count: rows hashed before
        the confirmation fields existed (only when this retry carries no confirmation,
        so new information is never swallowed), and rows hashed by server code that
        ignored an already-present ``actual_modules`` key.
        """
        if prior.request_hash == self.request_hash:
            return True
        if not (self.home_confirmed or self.away_confirmed) and prior.request_hash == (
            _legacy_request_hash(self.home, self.away, self.comment)
        ):
            return True
        return self.actual_modules_present and prior.request_hash == _request_hash(
            self.home, self.away, self.comment, self.home_confirmed, self.away_confirmed
        )

    def matches_row(self, match, reporter_id):
        """Whether ``match`` already holds exactly this result written by ``reporter_id``."""
        return (
            match.status == Match.Status.COMPLETED
            and match.home_goals == self.home
            and match.away_goals == self.away
            and match.comment == self.comment
            and match.home_confirmed == self.home_confirmed
            and match.away_confirmed == self.away_confirmed
            and match.reported_by_id == reporter_id
        )


def _normalize_reported_mac(reported_mac):
    if not isinstance(reported_mac, str):
        raise ValidationError("Enter a valid MAC address.")
    normalized = normalize_mac(reported_mac)
    if re.fullmatch(MAC_PATTERN, normalized) is None:
        raise ValidationError("Enter a valid MAC address.")
    return normalized


def _log_skipped_parse(reason, **extra):
    logger.info("actual_modules reconciliation skipped", extra={"reason": reason, **extra})


def _parse_module_row(row):
    """``(row_dict, None)`` for a well-formed row, else ``(None, extra)`` for the skip log."""
    if not isinstance(row, dict):
        return None, {}
    robot, mac, connected = row.get("robot"), row.get("mac"), row.get("connected")
    if not isinstance(robot, int) or isinstance(robot, bool):
        return None, {}
    if not isinstance(mac, str) or not isinstance(connected, bool):
        return None, {"robot": robot}
    clean_mac = mac.strip()
    # An invalid MAC is kept as-is so reconciliation logs skipped_invalid_mac with context.
    if clean_mac:
        with suppress(ValidationError):
            clean_mac = _normalize_reported_mac(clean_mac)
    return {"robot": robot, "mac": clean_mac, "connected": connected}, None


def _parse_actual_modules(value):
    """``(present, {"home": rows, "away": rows})``; malformed data is skipped, never a 422."""
    if value is _MISSING:
        return False, {"home": [], "away": []}
    parsed = {"home": [], "away": []}
    if not isinstance(value, dict):
        _log_skipped_parse("skipped_malformed_report")
        return True, parsed
    for side in ("home", "away"):
        rows = value.get(side)
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            _log_skipped_parse("skipped_malformed_side", side=side)
            continue
        if len(rows) > _MAX_ACTUAL_MODULE_ROWS_PER_SIDE:
            _log_skipped_parse(
                "skipped_too_many_rows",
                side=side,
                row_count=len(rows),
                row_limit=_MAX_ACTUAL_MODULE_ROWS_PER_SIDE,
            )
            rows = rows[:_MAX_ACTUAL_MODULE_ROWS_PER_SIDE]
        for row in rows:
            clean, skip_extra = _parse_module_row(row)
            if clean is None:
                _log_skipped_parse("skipped_malformed_row", side=side, **skip_extra)
            else:
                parsed[side].append(clean)
    return True, parsed


def _has_later_team_submission(team, current_match):
    """Whether a result for a later match of ``team`` was already submitted via the API."""
    m = "token__match__"
    same_stage = Q(**{f"{m}stage": current_match.stage})
    later_in_order = (
        Q(**{f"{m}stage__order__gt": current_match.stage.order})
        | (same_stage & Q(**{f"{m}sequence__gt": current_match.sequence}))
        | (
            same_stage
            & Q(**{f"{m}sequence": current_match.sequence})
            & Q(**{f"{m}pk__gt": current_match.pk})
        )
    )
    if current_match.scheduled_start is not None:
        later = Q(**{f"{m}scheduled_start__gt": current_match.scheduled_start}) | (
            Q(**{f"{m}scheduled_start__isnull": True}) & later_in_order
        )
    else:
        later = later_in_order
    return ResultSubmission.objects.filter(
        (Q(**{f"{m}home_team": team}) | Q(**{f"{m}away_team": team}))
        & ~Q(token__match=current_match)
        & later
    ).exists()


def _reconcile_row(team, profile, row):
    """Apply one reported module row; returns ``(reason, old_mac)`` for the log line."""
    number, reported_mac = row["robot"], row["mac"]
    if not 1 <= number <= profile.robots_per_team:
        return "skipped_unfielded_robot", None
    robot = Robot.objects.filter(team=team, number=number).first()
    if robot is None:
        return "skipped_missing_robot", None
    if not reported_mac:
        return "skipped_empty_mac", None
    try:
        reported_mac = _normalize_reported_mac(reported_mac)
    except ValidationError:
        return "skipped_invalid_mac", None
    modules = list(Module.objects.filter(robot=robot, module_type="comm").order_by("pk"))
    if not modules:
        return "skipped_no_module", None
    if len(modules) > 1:
        return "skipped_ambiguous_module", None
    module = modules[0]
    old_mac = module.mac_address
    if old_mac == reported_mac:
        return "skipped_unchanged", old_mac
    if (
        Module.objects.filter(tournament=module.tournament, mac_address=reported_mac)
        .exclude(pk=module.pk)
        .exists()
    ):
        return "skipped_duplicate_mac", old_mac
    module.mac_address = reported_mac
    try:
        module.save(update_fields=["mac_address", "updated_at"])
    except IntegrityError, ValidationError:
        return "skipped_save_error", old_mac
    return "applied", old_mac


def _reconcile_side_modules(match, side, team, rows):
    if not rows:
        return
    if team is None:
        side_reason = "skipped_missing_team"
    elif _has_later_team_submission(team, match):
        side_reason = "skipped_stale_report"
    elif (profile := getattr(team.league, "inspection_profile", None)) is None:
        side_reason = "skipped_no_profile"
    else:
        side_reason = None
    for row in rows:
        reason, old_mac = (side_reason, None) if side_reason else _reconcile_row(team, profile, row)
        logger.info(
            "actual_modules reconciliation %s",
            reason,
            extra={
                "reason": reason,
                "match_id": match.pk,
                "match_code": match.code,
                "side": side,
                "team_id": getattr(team, "pk", None),
                "robot": row["robot"],
                "old_mac": old_mac,
                "new_mac": row["mac"],
                "connected": row["connected"],
            },
        )


def _reconcile_actual_modules(match, submission, actual_modules):
    for side in ("home", "away"):
        team = getattr(match, f"{side}_team") if getattr(match, f"{side}_team_id") else None
        _reconcile_side_modules(match, side, team, actual_modules.get(side, []))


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


def _team_module_macs(team):
    """MAC of each fielded robot's comm module, indexed by robot number (``""`` for none)."""
    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return []
    by_robot = {}
    for mac, number in (
        Module.objects.filter(
            robot__team=team, module_type="comm", robot__number__lte=profile.robots_per_team
        )
        .order_by("robot__number", "mac_address")
        .values_list("mac_address", "robot__number")
    ):
        by_robot.setdefault(number, mac)
    return [by_robot.get(n, "") for n in range(1, profile.robots_per_team + 1)]


def _match_payload(match):
    tournament = match.stage.league.tournament
    today = tournament_today(tournament)
    payload = {"match_code": match.code}
    # Every per-side key is always present so the app parses unconditionally;
    # an unresolved placeholder side reports the empty/"missing" shape.
    for side in ("home", "away"):
        team = getattr(match, f"{side}_team") if getattr(match, f"{side}_team_id") else None
        payload[f"{side}_team"] = team.name if team else None
        payload[f"{side}_module_macs"] = _team_module_macs(team) if team else []
        payload[f"{side}_inspection_status"] = (
            team_inspection_status(team, today) if team else "missing"
        )
        payload[f"{side}_inspection_notes"] = team_inspection_notes(team, today) if team else []
        payload[f"{side}_inspection_robots"] = team_inspection_robots(team, today) if team else []
    payload.update(
        venue=match.venue.short_name if match.venue_id else None,
        scheduled_start=match.scheduled_start.isoformat() if match.scheduled_start else None,
        duration_seconds=int(effective_match_duration(match).total_seconds()),
        timezone=tournament.timezone,
        version=match.version,
        status=match.status,
    )
    return payload


@method_decorator(csrf_exempt, name="dispatch")
class MatchDetailAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="GET", block=False))
    def get(self, request):
        if getattr(request, "limited", False):
            return _json(429, ok=False, reason="rate_limited")
        token = authenticate_capability_token(request)
        if token is None:
            return _json(401, ok=False, reason="unauthorized")
        return _json(200, ok=True, **_match_payload(token.match))


def _scheduled_stale_retry_safe(match, submitted_version):
    """CatiGoal tolerance: a stale version is acceptable while the row is still scheduled
    and every audited update since only touched bookkeeping fields (not fixture identity)."""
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
        except TypeError, ValueError:
            continue
        if new_version <= submitted_version:
            break
        if set(changes) - _STALE_RETRY_BOOKKEEPING_FIELDS:
            return False
    return True


@method_decorator(csrf_exempt, name="dispatch")
class MatchResultAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="POST", block=False))
    def post(self, request):
        if getattr(request, "limited", False):
            return _json(429, ok=False, reason="rate_limited")
        token = authenticate_capability_token(request)
        if token is None:
            return _json(401, ok=False, reason="unauthorized")
        body = parse_json_body(request)
        if body is None:
            return _invalid({"__all__": ["malformed body"]})
        sub, errors = _Submission.parse(body)
        if errors:
            return _invalid(errors)

        replay = self._replay_response(token, sub)
        if replay is not None:
            return replay

        # Past here is NEW work, so a spent token must be refused before the CAS:
        # otherwise a consumed token with a fresh key could overwrite a reopened match.
        token.refresh_from_db(fields=["consumed_at"])
        if token.consumed_at is not None:
            current = Match.objects.get(pk=token.match_id)
            return _json(409, ok=False, reason="consumed", current=current_state(current))

        match = token.match
        payload = completion_payload(
            match,
            sub.home,
            sub.away,
            sub.comment,
            token.created_by,
            home_confirmed=sub.home_confirmed,
            away_confirmed=sub.away_confirmed,
        )
        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            return _invalid({k: list(v) for k, v in model_errors.items()})

        if self._commit(match, payload, sub.version, token):
            response = self._finalize(token, match, sub)
        else:
            response = self._recover_after_cas_miss(token, match, payload, sub)
        return response if response is not None else self._classify_failure(match)

    # -- steps -----------------------------------------------------------------

    def _replay_response(self, token, sub):
        """Stored response for a same-key replay; 409 for a same-key different payload."""
        prior = ResultSubmission.objects.filter(token=token, idempotency_key=sub.idem).first()
        if prior is None:
            return None
        if not sub.is_compatible_replay(prior):
            return _json(409, ok=False, reason="idempotency_key_reused")
        return JsonResponse(prior.response_body, status=prior.response_status)

    def _commit(self, match, payload, version, token):
        return commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=version,
            actor=token.created_by,
            extra_filters=_SCHEDULED_WITH_TEAMS,
        )

    def _finalize(self, token, match, sub):
        """Propagate, consume the token and record the reply; None if the token was
        consumed concurrently (caller classifies the failure)."""
        propagation_failed = not resolve_downstream_placeholders_best_effort(
            match, actor=token.created_by, expected_feeder_version=match.version
        )
        recorded = self._record(
            token, sub.idem, sub.request_hash, 200, self._success_body(match, propagation_failed)
        )
        if recorded is None:
            return None
        status, body, submission = recorded
        if not sub.is_compatible_replay(submission):
            return _json(409, ok=False, reason="idempotency_key_reused")
        if sub.actual_modules_present:
            _try_reconcile_actual_modules(match, submission, sub.actual_modules)
        return JsonResponse(body, status=status)

    def _recover_after_cas_miss(self, token, match, payload, sub):
        # A concurrent same-key request may have won between the replay check and the CAS.
        replay = self._replay_response(token, sub)
        if replay is not None:
            return replay

        # CatiGoal stale-retry tolerance: a refresh bumped the version but left the
        # row scheduled and only touched bookkeeping fields.
        current = Match.objects.get(pk=match.pk)
        if (
            current.status == Match.Status.SCHEDULED
            and current.version != sub.version
            and _scheduled_stale_retry_safe(current, sub.version)
            and self._commit(current, payload, current.version, token)
        ):
            response = self._finalize(token, current, sub)
            if response is not None:
                return response

        # Our own committed-but-unrecorded write (crash between CAS and _record): the
        # full field + reporter match means we never claim another user's completion.
        # Re-run propagation too; the original may have crashed before it ran. The
        # consumed_at pre-gate only saves work: the row lock in _record is the authority.
        current = Match.objects.get(pk=match.pk)
        if sub.matches_row(current, token.created_by_id) and (
            MatchCapabilityToken.objects.filter(pk=token.pk, consumed_at__isnull=True).exists()
        ):
            return self._finalize(token, current, sub)
        return None

    def _classify_failure(self, match):
        current = Match.objects.get(pk=match.pk)
        state = current_state(current)
        if current.status != Match.Status.SCHEDULED:
            return _json(
                409,
                ok=False,
                reason="terminal",
                current={**state, "reported_by": current.reported_by_id},
            )
        return _json(409, ok=False, reason="conflict", current=state)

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
        """Consume the token (at most once) and store the reply under a token row lock.

        Returns ``(status, body, submission)`` — the stored reply for a same-key replay —
        or None when the token was already consumed by a different submission.
        """
        try:
            with transaction.atomic():
                locked = MatchCapabilityToken.objects.select_for_update().get(pk=token.pk)
                if locked.consumed_at is not None:
                    existing = ResultSubmission.objects.filter(
                        token=token, idempotency_key=idem
                    ).first()
                    if existing is None:
                        return None
                    return existing.response_status, existing.response_body, existing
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
            # Same-key race the lock did not serialise (SQLite): return the winner's
            # reply; any other integrity error is re-raised rather than masked.
            winner = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
            if winner is not None:
                return winner.response_status, winner.response_body, winner
            raise
