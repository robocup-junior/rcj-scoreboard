"""JSON views for the referee result API (token-authenticated)."""

import hashlib
import json

from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_ratelimit.decorators import ratelimit

from soccer.models import Match, ResultSubmission
from soccer.scheduling import effective_match_duration
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.views import (
    _coerce_nonneg_int,
    commit_match_result_cas,
    shadow_validate_match_payload,
)

from .auth import authenticate_capability_token


def _request_hash(home, away, comment):
    blob = json.dumps({"home_goals": home, "away_goals": away, "comment": comment}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _match_payload(match):
    tournament = match.stage.league.tournament
    return {
        "match_code": match.code,
        "home_team": match.home_team.name if match.home_team_id else None,
        "away_team": match.away_team.name if match.away_team_id else None,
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
        comment = body.get("comment", "") or ""
        if not isinstance(comment, str):
            errors["comment"] = ["must be a string"]
        elif "\x00" in comment:
            errors["comment"] = ["must not contain NUL bytes"]
        if errors:
            return JsonResponse({"ok": False, "reason": "invalid", "errors": errors}, status=422)

        idem = idem.strip()[:128]
        comment = comment.strip()[:2000]
        req_hash = _request_hash(home, away, comment)

        prior = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
        if prior is not None:
            if prior.request_hash != req_hash:
                return JsonResponse({"ok": False, "reason": "idempotency_key_reused"}, status=409)
            return JsonResponse(prior.response_body, status=prior.response_status)

        match = token.match
        tournament = match.stage.league.tournament
        hp, ap = Match.auto_points_for(home, away, tournament)
        payload = {
            "status": Match.Status.COMPLETED,
            "home_goals": home,
            "away_goals": away,
            "home_points": hp,
            "away_points": ap,
            "comment": comment,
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
            status, out = self._finalize(token, idem, req_hash, 200, out)
            return JsonResponse(out, status=status)

        # CAS miss. Re-check the idempotency table first: a concurrent same-key
        # request may have won the CAS and finalized between our top-of-handler
        # lookup and here.
        prior = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
        if prior is not None:
            return JsonResponse(prior.response_body, status=prior.response_status)

        current = Match.objects.get(pk=match.pk)
        # Recognize our OWN committed-but-unfinalized write (a crash between the
        # CAS commit and _finalize). Gated on:
        #   - consumed_at IS NULL: a fully-processed token must not accept a new
        #     idempotency key as a fresh "replay" (single-use enforcement);
        #   - a full field match incl. comment AND reporter: so we never claim a
        #     completion another user (e.g. a Host entering by hand) made.
        # Re-run propagation here too — the original may have crashed after the
        # CAS commit but before propagation ran.
        if (
            token.consumed_at is None
            and current.status == Match.Status.COMPLETED
            and current.home_goals == home
            and current.away_goals == away
            and current.comment == comment
            and current.reported_by_id == token.created_by_id
        ):
            propagation_failed = not resolve_downstream_placeholders_best_effort(
                current, actor=token.created_by, expected_feeder_version=current.version
            )
            out = self._success_body(current, propagation_failed)
            status, out = self._finalize(token, idem, req_hash, 200, out)
            return JsonResponse(out, status=status)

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
            "version": match.version,
            "propagation_failed": propagation_failed,
        }

    def _finalize(self, token, idem, req_hash, status, out):
        """Persist consumed_at + the ResultSubmission, then return the
        ``(status, body)`` to send. If a concurrent finalize already won the
        ``(token, idempotency_key)`` row, return that winner's stored response
        instead, so the same key always yields one canonical reply.
        """
        try:
            with transaction.atomic():
                if token.consumed_at is None:
                    token.consumed_at = timezone.now()
                    token.save(update_fields=["consumed_at"])
                ResultSubmission.objects.create(
                    token=token,
                    idempotency_key=idem,
                    request_hash=req_hash,
                    response_status=status,
                    response_body=out,
                )
            return status, out
        except IntegrityError:
            # A concurrent finalize for the same key already won — return its
            # stored response rather than our (rolled-back) local one.
            winner = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
            if winner is not None:
                return winner.response_status, winner.response_body
            return status, out
