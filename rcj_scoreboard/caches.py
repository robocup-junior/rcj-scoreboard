"""Cache-backend classification for the production-safety tripwires.

Kept out of settings.py (like `hosts.is_loopback_host`) so the rule can
be unit-tested without re-importing settings under a mutated
environment.

Why settings cares: every rate limit in the app — login, the referee
API — is a counter in Django's default cache. A process-local backend
gives each gunicorn worker its own counter and wipes it on redeploy, so
the advertised rate is silently multiplied by the worker count and reset
at will. That is a security control that only appears to exist.
"""

# Backends that cannot hold a counter shared across worker processes.
# LocMemCache is per-process by construction; DummyCache stores nothing
# at all, so a limit built on it never triggers.
_PER_PROCESS_BACKENDS = frozenset(
    {
        "django.core.cache.backends.locmem.LocMemCache",
        "django.core.cache.backends.dummy.DummyCache",
    }
)


def is_per_process_cache(backend):
    """True if `backend` (a CACHES BACKEND dotted path) cannot share
    state between processes.

    Unknown and empty paths return False: a third-party backend is
    assumed shared, and a malformed CACHES entry is somebody else's
    error to report clearly.
    """
    if not backend:
        return False
    return backend in _PER_PROCESS_BACKENDS
