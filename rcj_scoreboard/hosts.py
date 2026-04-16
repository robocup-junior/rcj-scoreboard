"""Host-name helpers used by `settings.py` production-safety tripwires.

Lives in its own module so coverage can omit `settings.py` (which is
import-time config full of branches that don't execute under pytest)
without also hiding this helper — which IS product logic, exercised
by `tests/test_prod_safety.py`.
"""

import ipaddress


def is_loopback_host(host: str) -> bool:
    """True if `host` matches the loopback class.

    Blocks: `localhost`, `LOCALHOST`, `localhost.`, `.localhost`,
    `*.localhost`, `127.0.0.1`, all of `127.0.0.0/8`, `::1`, `[::1]`.
    Django accepts all of these as valid ALLOWED_HOSTS entries, so a
    naive exact-match tripwire misses most of them.
    """
    h = host.strip().lower().rstrip(".")
    # Strip Django's wildcard-subdomain markers (`.example.com`,
    # `*.example.com`) so `.localhost` / `*.localhost` normalize to
    # `localhost` before comparison.
    h = h.lstrip(".*")
    # Strip IPv6 literal brackets: `[::1]` -> `::1`.
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return h == "localhost"
