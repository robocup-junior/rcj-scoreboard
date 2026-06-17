"""Bearer-token authentication for the referee result API."""

from __future__ import annotations

from core.scopes import can_enter_results
from soccer.models import MatchCapabilityToken

_PREFIX = "Bearer "


def authenticate_capability_token(request) -> MatchCapabilityToken | None:
    """Return the live, authorized MatchCapabilityToken for the request's
    bearer credential, or None.

    Re-checks the minting user's membership on every call so a revoked
    Editor loses the token before its TTL expires.
    """
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if not header.startswith(_PREFIX):
        return None
    selector, sep, secret = header[len(_PREFIX) :].strip().partition(".")
    if not sep or not selector or not secret:
        return None
    try:
        token = MatchCapabilityToken.objects.select_related(
            "match__stage__league__tournament",
            "match__home_team",
            "match__away_team",
            "match__venue",
            "created_by",
        ).get(selector=selector)
    except MatchCapabilityToken.DoesNotExist:
        return None
    if not token.verify_secret(secret) or not token.is_live():
        return None
    user = token.created_by
    tournament = token.match.stage.league.tournament
    if not user.is_active or not can_enter_results(user, tournament):
        return None
    return token
