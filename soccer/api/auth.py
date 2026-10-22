"""Bearer-token authentication for the referee result API."""

from __future__ import annotations

from soccer.models import MatchCapabilityToken
from soccer.permissions import can_edit_match

_PREFIX = "Bearer "


def bearer_credentials(request) -> tuple[str, str] | None:
    """``(selector, secret)`` from a ``Bearer <selector>.<secret>`` header, or None."""
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if not header.startswith(_PREFIX):
        return None
    selector, sep, secret = header[len(_PREFIX) :].strip().partition(".")
    if not sep or not selector or not secret:
        return None
    return selector, secret


def authenticate_capability_token(request) -> MatchCapabilityToken | None:
    """The live token for a ``Bearer <selector>.<secret>`` header, or None.

    The minter's edit right is re-checked per call, so a revoked results-entry role or
    unassigned referee loses the token before its TTL expires.
    """
    credentials = bearer_credentials(request)
    if credentials is None:
        return None
    selector, secret = credentials
    try:
        token = MatchCapabilityToken.objects.select_related(
            "match__stage__league__tournament",
            "match__home_team",
            "match__away_team",
            "match__field",
            "created_by",
        ).get(selector=selector)
    except MatchCapabilityToken.DoesNotExist:
        return None
    if not token.verify_secret(secret) or not token.is_live():
        return None
    if not can_edit_match(token.created_by, token.match):
        return None
    return token
