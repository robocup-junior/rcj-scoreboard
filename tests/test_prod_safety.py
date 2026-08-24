"""Regression tests for the production-safety tripwires in settings.

These tests exercise the `is_loopback_host` helper directly to lock
in its behavior against the earlier exact-match tripwire that missed
localhost-class aliases (`.localhost`, `[::1]`, `127.0.0.2`, etc.).
The tripwire itself runs at settings-import time so we can't
meaningfully re-test it here without subprocess isolation; exercising
the helper is the practical next best thing.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from rcj_scoreboard.caches import is_per_process_cache
from rcj_scoreboard.hosts import is_loopback_host

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _boot_settings(**overrides):
    """Import settings in a clean subprocess and return the result.

    The tripwires run at settings-import time, so in-process
    `override_settings` cannot reach them. A subprocess with an explicit
    environment can: every value below is passed explicitly, so the
    developer's `.env` (which sets DEBUG=1) cannot mask the result —
    django-environ's `read_env` only fills in vars that are unset.
    """
    env = {
        "PATH": os.environ["PATH"],
        "DJANGO_SETTINGS_MODULE": "rcj_scoreboard.settings",
        "DEBUG": "0",
        "DJANGO_SECRET_KEY": "subprocess-check-not-a-real-key",
        "ALLOWED_HOSTS": "scores.example.org",
        "DATABASE_URL": "sqlite:///unused-by-this-check.sqlite3",
    }
    env.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup()"],
        cwd=_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST",
        "Localhost",
        "localhost.",
        ".localhost",
        "*.localhost",
        "127.0.0.1",
        "127.0.0.2",
        "127.255.255.254",
        "::1",
        "[::1]",
    ],
)
def test_loopback_hosts_are_rejected(host):
    assert is_loopback_host(host), f"{host!r} should be flagged as loopback"


@pytest.mark.parametrize(
    "host",
    [
        "prod.example.com",
        "web",
        "rcj.org",
        "0.0.0.0",
        "10.0.0.1",
        "192.168.1.1",
        "2001:db8::1",
    ],
)
def test_real_hosts_are_not_rejected(host):
    assert not is_loopback_host(host), f"{host!r} should not be flagged as loopback"


# ---------------------------------------------------------------------------
# Cache backend — rate limits are only real if the counter is shared
# ---------------------------------------------------------------------------
#
# The app defined no CACHES at all, so Django's LocMemCache default
# applied: one counter per gunicorn worker (the production stack runs
# two), reset on every deploy. A "20/hour" login limit was really
# 20/hour *per worker*, and DummyCache would discard the counter
# entirely. Both make every ratelimit decorator decorative.


@pytest.mark.parametrize(
    "backend",
    [
        "django.core.cache.backends.locmem.LocMemCache",
        "django.core.cache.backends.dummy.DummyCache",
    ],
)
def test_per_process_cache_backends_are_flagged(backend):
    assert is_per_process_cache(backend), f"{backend!r} cannot hold a shared counter"


@pytest.mark.parametrize(
    "backend",
    [
        "django.core.cache.backends.db.DatabaseCache",
        "django.core.cache.backends.redis.RedisCache",
        "django.core.cache.backends.memcached.PyMemcacheCache",
        "django.core.cache.backends.memcached.PyLibMCCache",
        # Shared only if the directory is shared, but that is an operator
        # choice we cannot inspect — do not block it.
        "django.core.cache.backends.filebased.FileBasedCache",
        "some.third_party.RedisClusterCache",
    ],
)
def test_shared_cache_backends_are_not_flagged(backend):
    assert not is_per_process_cache(backend), f"{backend!r} should be accepted"


def test_missing_backend_is_not_flagged():
    """A malformed CACHES dict is a different error; the tripwire should
    not turn it into a confusing complaint about process-local caches."""
    assert not is_per_process_cache("")
    assert not is_per_process_cache(None)


# --- the tripwire itself, exercised at settings-import time --------------


def test_default_cache_refuses_to_boot_with_debug_false():
    """Unset CACHE_URL falls back to LocMem. That is correct for
    `runserver` and wrong for a multi-worker deployment, so DEBUG=False
    must refuse it rather than silently weaken every rate limit."""
    result = _boot_settings()
    assert result.returncode != 0
    assert "not shared across worker processes" in result.stderr


def test_shared_cache_boots_with_debug_false():
    result = _boot_settings(CACHE_URL="dbcache://rcj_cache_table")
    assert result.returncode == 0, result.stderr


def test_per_process_cache_can_be_allowed_explicitly():
    """The escape hatch the test suite itself relies on."""
    result = _boot_settings(ALLOW_PER_PROCESS_CACHE="1")
    assert result.returncode == 0, result.stderr
