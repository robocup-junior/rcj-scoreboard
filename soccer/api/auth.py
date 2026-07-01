"""Bearer-token authentication for the referee result API."""

from __future__ import annotations

from soccer.models import MatchCapabilityToken
from soccer.permissions import can_edit_match

_PREFIX = "Bearer "


def authenticate_capability_token(request) -> MatchCapabilityToken | None:
    """Return the live, authorized MatchCapabilityToken for the request's
    bearer credential, or None.

    Re-checks the minting user's per-match edit rights on every call
    (via can_edit_match) so a revoked editor — or a referee whose
    assignment is removed or whose account is deactivated — loses the
    token before its TTL expires.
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
    # can_edit_match folds in both grants (tournament editor OR referee
    # assigned to this match) and fails closed on inactive principals, so
    # it is the single source of truth for "may this creator still act on
    # this match" — matching the widened mint view.
    if not can_edit_match(token.created_by, token.match):
        return None
    return token
