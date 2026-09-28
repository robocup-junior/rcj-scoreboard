"""Settings tripwire helpers, kept out of settings.py so they stay under coverage."""

import ipaddress


def is_loopback_host(host: str) -> bool:
    """True for every loopback spelling ALLOWED_HOSTS accepts (wildcards, brackets, 127/8)."""
    name = host.strip().lower().rstrip(".").lstrip(".*")
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return name == "localhost"
