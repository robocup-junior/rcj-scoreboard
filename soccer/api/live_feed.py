"""The game controllers' API (v1, ``docs/game-controllers.md``): ``GET /api/v1/live/matches/``
lists the matches a controller can load, ``POST /api/v1/live/events/`` takes the state of one.

Answers to an update: 202 ``{"ok": true, "subject", "status"}`` (plus ``"final": "staged"``
for a final: a feed final never saves itself), 400 ``{"ok": false, "errors"}``, 401, 429. Beyond the
contract: 403 when the body names a match outside the token's league or field or the token
has stored too many updates, and 423
when the tournament is archived; a controller treats every 4xx but 429 as permanent.

Browser tools post cross-origin, so the view answers the CORS preflight itself; no cookies
are involved, so any origin may.
"""

from __future__ import annotations

import json
from datetime import timedelta

from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_ratelimit.decorators import ratelimit

from core.ratelimit import client_ip
from core.roles import Cap
from core.scopes import can
from soccer.api.auth import (
    LIVE_ADDRESS_RATE,
    LIVE_RATE,
    LIVE_RETRY_AFTER,
    LIVE_TOKEN_RATE,
    bearer_credentials,
)
from soccer.models import LiveFeedToken
from soccer.services import live_feed as feed

LAST_USED_EVERY = timedelta(minutes=1)


def _session_of(request) -> str:
    """The body's ``event_id`` without its number; empty when the body does not say."""
    if len(request.body) > feed.MAX_BODY:
        return ""
    try:
        raw = json.loads(request.body.decode("utf-8"))
    except UnicodeDecodeError, ValueError, RecursionError:
        return ""
    event_id = raw.get("event_id") if isinstance(raw, dict) else None
    return event_id.rpartition("-")[0][: feed.MAX_TEXT] if isinstance(event_id, str) else ""


def token_key(group, request):
    """The verified token's selector, else the address (as ``capability_token_key``)."""
    credentials = None if getattr(request, "limited", False) else bearer_credentials(request)
    if credentials is not None:
        selector, secret = credentials
        token = LiveFeedToken.objects.only("verifier_hash").filter(selector=selector).first()
        if token is not None and token.verify_secret(secret):
            return f"live:{selector}"
    return f"ip:{client_ip(group, request)}"


def session_key(group, request):
    """The token and the body's session: one tournament token feeds many controllers at once.
    The sender names the session, so ``token_key`` limits all of them together first."""
    key = token_key(group, request)
    return key if key.startswith("ip:") else f"{key}:{_session_of(request)}"


def authenticate(request) -> LiveFeedToken | None:
    """The live token of the ``Bearer <selector>.<secret>`` header, or None.

    Its minter must still be active and still hold the tournament's settings capability, so
    removing a host retires the feeds they set up before the tokens expire.
    """
    credentials = bearer_credentials(request)
    if credentials is None:
        return None
    selector, secret = credentials
    token = (
        LiveFeedToken.objects.select_related("tournament", "league", "field", "created_by")
        .filter(selector=selector)
        .first()
    )
    if token is None or not token.verify_secret(secret) or not token.is_live():
        return None
    if not token.created_by.is_active or not can(
        token.created_by, token.tournament, Cap.TOURNAMENT_SETTINGS
    ):
        return None
    return token


def _cors(response):
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    response["Access-Control-Max-Age"] = "600"
    return response


def _json(code, **body):
    return _cors(JsonResponse(body, status=code))


class _ControllerView(View):
    def dispatch(self, request, *args, **kwargs):
        # Before the limits and the sign-in, which take time that the match clock did not.
        self.received_at = timezone.now()
        return super().dispatch(request, *args, **kwargs)

    def _authenticate(self, request):
        """``(token, None)`` or ``(None, refusal)``."""
        if getattr(request, "limited", False):
            refusal = _json(429, ok=False, reason="rate_limited")
            refusal["Retry-After"] = str(LIVE_RETRY_AFTER)
            return None, refusal
        token = authenticate(request)
        if token is None:
            return None, _json(401, ok=False, reason="unauthorized")
        if token.tournament.is_archived:
            return None, _json(423, ok=False, reason="archived")
        return token, None

    def options(self, request, *args, **kwargs):
        return _cors(HttpResponse(status=204))

    def http_method_not_allowed(self, request, *args, **kwargs):
        return _cors(super().http_method_not_allowed(request, *args, **kwargs))


class LiveMatchesAPIView(_ControllerView):
    http_method_names = ["get", "options"]

    @method_decorator(ratelimit(key=client_ip, rate=LIVE_ADDRESS_RATE, method="GET", block=False))
    @method_decorator(ratelimit(key=token_key, rate=LIVE_RATE, method="GET", block=False))
    def get(self, request):
        token, refusal = self._authenticate(request)
        if refusal is not None:
            return refusal
        return _json(
            200,
            ok=True,
            tournament=token.tournament.name,
            matches=feed.loadable_matches(token),
        )


@method_decorator(csrf_exempt, name="dispatch")
class LiveEventsAPIView(_ControllerView):
    http_method_names = ["post", "options"]

    @method_decorator(ratelimit(key=client_ip, rate=LIVE_ADDRESS_RATE, method="POST", block=False))
    @method_decorator(ratelimit(key=token_key, rate=LIVE_TOKEN_RATE, method="POST", block=False))
    @method_decorator(ratelimit(key=session_key, rate=LIVE_RATE, method="POST", block=False))
    def post(self, request):
        token, refusal = self._authenticate(request)
        if refusal is not None:
            return refusal
        if len(request.body) > feed.MAX_BODY:
            return _json(400, ok=False, errors={"__all__": ["body larger than 64 KiB"]})
        try:
            raw = json.loads(request.body.decode("utf-8"))
        except UnicodeDecodeError, ValueError, RecursionError:
            raw = None
        body, errors = feed.parse(raw, self.received_at)
        if errors:
            return _json(400, ok=False, errors=errors)
        self._touch(token)
        try:
            outcome = feed.ingest(token, body)
        except feed.OutsideToken as exc:
            return _json(403, ok=False, errors={"subject": [str(exc)]})
        except feed.TokenFull:
            message = "this token has stored its last update; an organizer has to create a new one"
            return _json(403, ok=False, errors={"__all__": [message]})
        out = {"ok": True, "subject": outcome.subject, "status": outcome.status}
        if outcome.final:
            out["final"] = outcome.final
        return _json(202, **out)

    @staticmethod
    def _touch(token):
        now = timezone.now()
        if token.last_used_at is None or token.last_used_at < now - LAST_USED_EVERY:
            LiveFeedToken.objects.filter(pk=token.pk).update(last_used_at=now)
