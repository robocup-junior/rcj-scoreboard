"""Rate limits several pages share: who a client is, and the budgets."""

import ipaddress

from django.conf import settings
from django_ratelimit.core import is_ratelimited

_UNKNOWN = "unknown"


def _masked(ip):
    """Group an address by network like django-ratelimit's own ``key="ip"`` (IPv6 -> /64)."""
    mask = getattr(settings, "RATELIMIT_IPV6_MASK", 64) if ":" in ip else 32
    try:
        return str(ipaddress.ip_network(f"{ip}/{mask}", strict=False).network_address)
    except ValueError:
        return ip


def client_ip(group, request):
    """The real client address, as a django-ratelimit key.

    ``key="ip"`` is REMOTE_ADDR, which behind the required reverse proxy is the proxy itself,
    so every caller would share one bucket. X-Forwarded-For is caller-writable, so it is only
    trusted as far as ``TRUSTED_PROXY_HOPS``: the client is the N-th entry from the right.
    Falls back to REMOTE_ADDR when the header is missing or has fewer entries than configured
    (the request did not traverse the expected chain). IPv6 clients are grouped by /64, so
    rotating addresses inside one prefix does not mint fresh buckets.
    """
    remote_addr = request.META.get("REMOTE_ADDR") or _UNKNOWN
    hops = getattr(settings, "TRUSTED_PROXY_HOPS", 0)
    if hops < 1:
        return _masked(remote_addr)
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    entries = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(entries) < hops:
        return _masked(remote_addr)
    return _masked(entries[-hops])


def spent(request, group: str, rate: str, key) -> bool:
    """Count this request against the budget ``group``; whether ``key`` has used it up."""
    return is_ratelimited(request, group=group, key=key, rate=rate, increment=True)


def submit_budget_spent(request) -> bool:
    """:func:`spent` for what a signed-in person sends to a tournament: their application, their
    questions and a request to retract share one budget."""
    return spent(request, "core.volunteer.submit", "10/h", "user")
