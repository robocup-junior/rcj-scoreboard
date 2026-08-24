"""Rate-limit key callables shared across apps.

django-ratelimit's built-in ``key="ip"`` resolves to ``REMOTE_ADDR``.
Behind the TLS-terminating reverse proxy that `docs/deploy.md` requires,
that is the proxy's own address on every request, so every caller shares
a single bucket — the limit stops being per-client and becomes a global
cap that legitimate traffic hits first.

``client_ip`` reads the real client from ``X-Forwarded-For`` instead,
but only when an operator has explicitly declared how many proxies sit
in front of the app. That header is caller-writable: any client can send
``X-Forwarded-For: 1.2.3.4`` and, if we trusted it blindly, pick its own
bucket key and bypass the limit entirely. The opt-in mirrors how
``USE_X_FORWARDED_PROTO`` gates ``SECURE_PROXY_SSL_HEADER`` in settings.
"""

from django.conf import settings

# Returned when REMOTE_ADDR is absent (misconfigured proxy stripping it).
# A constant keeps the key hashable; None would blow up in the backend.
_UNKNOWN = "unknown"


def client_ip(group, request):
    """Best-effort real client address, as a django-ratelimit key.

    With ``TRUSTED_PROXY_HOPS = N`` (default 0), the right-most ``N``
    entries of ``X-Forwarded-For`` were written by infrastructure we
    control, so the client is the ``N``-th entry from the right.
    Everything left of it was supplied by the caller and is forged.

    Falls back to ``REMOTE_ADDR`` whenever the header cannot be trusted
    to hold the client at that position — including when it carries
    *fewer* entries than configured, which means the request did not
    traverse the expected chain. Taking the left-most entry there would
    hand the bucket key straight to the caller.
    """
    remote_addr = request.META.get("REMOTE_ADDR") or _UNKNOWN

    hops = getattr(settings, "TRUSTED_PROXY_HOPS", 0)
    if hops < 1:
        return remote_addr

    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    entries = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(entries) < hops:
        return remote_addr
    return entries[-hops]
