"""Rate-limit key callable for the referee result API.

The API is credential-based, so the honest bucket is the credential —
one allowance per minted capability token, i.e. per referee per match —
rather than the source address. At a competition every phone sits behind
one venue NAT/proxy address, so an address-keyed limit is shared by the
whole field and the app starts 429-ing mid-match.

Callers with no usable credential fall back to an address bucket, so an
unauthenticated flood cannot consume a referee's allowance.
"""

from core.ratelimit import client_ip

from .auth import _PREFIX


def capability_token_key(group, request):
    """Bucket on the bearer token's selector, else on the client address.

    Only the selector (the public lookup half of ``<selector>.<secret>``)
    enters the key: it reaches the cache backend and may surface in logs,
    so the secret half must never appear. No validation happens here —
    an invalid selector simply gets its own bucket, and authentication
    still rejects it downstream.
    """
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if header.startswith(_PREFIX):
        selector, sep, secret = header[len(_PREFIX) :].strip().partition(".")
        if sep and selector and secret:
            return f"tok:{selector}"
    return f"ip:{client_ip(group, request)}"
