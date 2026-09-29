"""Cache-backend classification for the production-safety tripwire in settings.py.

Every rate limit is a counter in the default cache; a process-local backend gives each
gunicorn worker its own counter and wipes it on redeploy.
"""

# LocMemCache is per-process; DummyCache stores nothing, so a limit built on it never triggers.
_PER_PROCESS_BACKENDS = frozenset(
    {
        "django.core.cache.backends.locmem.LocMemCache",
        "django.core.cache.backends.dummy.DummyCache",
    }
)


def is_per_process_cache(backend):
    """True if the CACHES BACKEND path cannot share state between processes.

    Unknown and empty paths are False: a third-party backend is assumed shared, and a
    malformed CACHES entry is reported elsewhere.
    """
    return bool(backend) and backend in _PER_PROCESS_BACKENDS
