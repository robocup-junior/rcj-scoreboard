"""Rate-limit keys for the referee result API.

The honest bucket is the credential (one allowance per minted token), not the address: at a
field every phone shares one NAT/proxy address. An outer per-address limit (``ADDRESS_RATE``)
only bounds the database lookups an unauthenticated flood can cause; it is set far above any
legitimate aggregate so a whole field behind one address is not throttled.
"""

from core.ratelimit import client_ip
from soccer.api.auth import bearer_credentials
from soccer.models import MatchCapabilityToken

ADDRESS_RATE = "6000/h"


def capability_token_key(group, request):
    """The verified bearer token's selector, else the address.

    Keying on an unverified selector would let a caller mint a fresh bucket per request, or
    burn a real token's allowance with a wrong secret, so the secret is verified first (only
    the selector enters the key). Once the outer address limit has tripped, skip the token
    lookup so a flood of forged selectors cannot cause unbounded database queries.
    """
    credentials = None if getattr(request, "limited", False) else bearer_credentials(request)
    if credentials is not None:
        selector, secret = credentials
        token = MatchCapabilityToken.objects.only("verifier_hash").filter(selector=selector).first()
        if token is not None and token.verify_secret(secret):
            return f"tok:{selector}"
    return f"ip:{client_ip(group, request)}"
