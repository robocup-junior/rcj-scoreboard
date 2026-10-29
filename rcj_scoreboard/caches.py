"""Cache-backend classification for the production-safety tripwire in settings.py, and
the database-cache options that keep rate-limit counters.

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


_DATABASE_CACHE = "django.core.cache.backends.db.DatabaseCache"
# The longest rate-limit window (every limit is "/h") plus django-ratelimit's 5 s expiry fudge.
COUNTER_TIMEOUT = 3600 + 5
# Live counters a flood must create within an hour before culling can drop one.
COUNTER_MAX_ENTRIES = 100_000


def keep_counters_for_their_window(config):
    """A DatabaseCache ``CACHES`` entry that keeps rate-limit counters for their whole window.

    Its defaults lose them early: ``incr`` re-sets a counter with the default ``TIMEOUT``
    (300 s), so an hourly count ends after 5 idle minutes, and past ``MAX_ENTRIES`` (300)
    it culls live entries, so a burst of distinct clients resets every count. A
    ``TIMEOUT`` or ``MAX_ENTRIES`` given in ``CACHE_URL`` still wins. Other backends are
    returned unchanged.
    """
    if config.get("BACKEND") != _DATABASE_CACHE:
        return config
    options = {"MAX_ENTRIES": COUNTER_MAX_ENTRIES, **config.get("OPTIONS", {})}
    return {"TIMEOUT": COUNTER_TIMEOUT, **config, "OPTIONS": options}
