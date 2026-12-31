"""Rate-limit keys and connection limits shared across apps."""

import ipaddress
import time
from collections import Counter

from django.conf import settings

_UNKNOWN = "unknown"


def _masked(ip):
    """Group an address by network like django-ratelimit's own ``key="ip"`` (IPv6 -> /64)."""
    mask = getattr(settings, "RATELIMIT_IPV6_MASK", 64) if ":" in ip else 32
    try:
        return str(ipaddress.ip_network(f"{ip}/{mask}", strict=False).network_address)
    except ValueError:
        return ip


def _client(remote_addr, forwarded):
    """The client behind ``TRUSTED_PROXY_HOPS`` proxies; see ``client_ip``."""
    remote_addr = remote_addr or _UNKNOWN
    hops = getattr(settings, "TRUSTED_PROXY_HOPS", 0)
    if hops < 1:
        return _masked(remote_addr)
    entries = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(entries) < hops:
        return _masked(remote_addr)
    return _masked(entries[-hops])


def client_ip(group, request):
    """The real client address, as a django-ratelimit key.

    ``key="ip"`` is REMOTE_ADDR, which behind the required reverse proxy is the proxy itself,
    so every caller would share one bucket. X-Forwarded-For is caller-writable, so it is only
    trusted as far as ``TRUSTED_PROXY_HOPS``: the client is the N-th entry from the right.
    Falls back to REMOTE_ADDR when the header is missing or has fewer entries than configured
    (the request did not traverse the expected chain). IPv6 clients are grouped by /64, so
    rotating addresses inside one prefix does not mint fresh buckets.
    """
    return _client(request.META.get("REMOTE_ADDR"), request.META.get("HTTP_X_FORWARDED_FOR", ""))


def socket_client_ip(scope):
    """``client_ip`` for what the entry point answers itself, so that Django never sees it: a
    WebSocket, or a page that asks for the live scores.

    Repeated X-Forwarded-For headers are joined with a comma, as they are for Django.
    """
    client = scope.get("client")
    forwarded = b",".join(
        value for name, value in scope["headers"] if name.lower() == b"x-forwarded-for"
    )
    return _client(client[0] if client else None, forwarded.decode("latin-1"))


class Places:
    """The connections of one kind that are open in this process, counted per client address,
    so that one address cannot take them all. Every web process counts its own."""

    def __init__(self):
        self.count = 0
        self._of = Counter()

    def take(self, address, *, total, per_address) -> bool:
        """Whether ``address`` got a place. It has to ``give_back`` the one it got."""
        if self.count >= total or self._of[address] >= per_address:
            return False
        self.count += 1
        self._of[address] += 1
        return True

    def give_back(self, address):
        self.count -= 1
        self._of[address] -= 1
        if not self._of[address]:
            del self._of[address]  # or the addresses seen once would stay for good


class Requests:
    """The requests of one kind in the current ``seconds``, counted per client address in the
    memory of this process: for answers so cheap that a look into the cache would cost more."""

    def __init__(self, seconds):
        self.seconds = seconds
        self._span = None
        self._of = Counter()

    def take(self, address, *, limit) -> bool:
        """Whether ``address`` may have one more answer now."""
        span = time.monotonic() // self.seconds
        if span != self._span:
            self._span, self._of = span, Counter()
        self._of[address] += 1
        return self._of[address] <= limit
