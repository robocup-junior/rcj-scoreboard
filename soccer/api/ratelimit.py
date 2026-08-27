"""Rate-limit key callable for the referee result API.

The API is credential-based, so the honest bucket is the credential —
one allowance per minted capability token, i.e. per referee per match —
rather than the source address. At a competition every phone sits behind
one venue NAT/proxy address, so an address-keyed limit is shared by the
whole field and the app starts 429-ing mid-match.

The credential must be *verified* before it may name a bucket: this key
callable runs before authentication, so keying on an unverified selector
would let any caller mint a fresh bucket per request (rotate selectors,
bypass the limit) or spend a real token's allowance by pairing its
public selector with a wrong secret. Callers without a verified
credential share address buckets instead, so an unauthenticated flood
can neither consume a referee's allowance nor escape its own.
"""

from core.ratelimit import client_ip
from soccer.models import MatchCapabilityToken

from .auth import _PREFIX


def capability_token_key(group, request):
    """Bucket on the verified bearer token's selector, else the address.

    Only the selector (the public lookup half of ``<selector>.<secret>``)
    enters the key: it reaches the cache backend and may surface in logs,
    so the secret half must never appear. The secret is verified with the
    same constant-time check authentication uses, but liveness and
    permissions are not — identity picks the bucket; authorization stays
    downstream.
    """
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if header.startswith(_PREFIX):
        selector, sep, secret = header[len(_PREFIX) :].strip().partition(".")
        if sep and selector and secret:
            token = (
                MatchCapabilityToken.objects.only("verifier_hash").filter(selector=selector).first()
            )
            if token is not None and token.verify_secret(secret):
                return f"tok:{selector}"
    return f"ip:{client_ip(group, request)}"
