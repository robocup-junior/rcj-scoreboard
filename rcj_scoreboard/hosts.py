"""Host-name helpers for the settings tripwires (kept out of settings.py so
they stay under coverage)."""

import ipaddress


def is_loopback_host(host: str) -> bool:
    """True for every loopback spelling Django accepts in ALLOWED_HOSTS:
    `localhost` (any case, trailing dot, `.`/`*.` wildcard), 127.0.0.0/8, `::1`, `[::1]`."""
    h = host.strip().lower().rstrip(".").lstrip(".*")
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return h == "localhost"
