import datetime
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.cache.backends.db import DatabaseCache
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from rcj_scoreboard.caches import (
    COUNTER_MAX_ENTRIES,
    COUNTER_TIMEOUT,
    is_per_process_cache,
    keep_counters_for_their_window,
)
from rcj_scoreboard.hosts import is_loopback_host

LOOPBACK = ["localhost", "LOCALHOST", "localhost.", ".localhost", "*.localhost", "::1", "[::1]"]
LOOPBACK += ["127.0.0.1", "127.0.0.2", "127.255.255.254"]
NOT_LOOPBACK = ["prod.example.com", "web", "rcj.org", "0.0.0.0", "10.0.0.1", "192.168.1.1"]
NOT_LOOPBACK += ["2001:db8::1"]


@pytest.mark.parametrize("host", LOOPBACK)
def test_loopback_hosts_detected(host):
    assert is_loopback_host(host) is True


@pytest.mark.parametrize("host", NOT_LOOPBACK)
def test_real_hosts_pass(host):
    assert is_loopback_host(host) is False


PER_PROCESS = [
    "django.core.cache.backends.locmem.LocMemCache",
    "django.core.cache.backends.dummy.DummyCache",
]
SHARED = [
    "django.core.cache.backends.db.DatabaseCache",
    "django.core.cache.backends.redis.RedisCache",
    "django.core.cache.backends.memcached.PyMemcacheCache",
    "django.core.cache.backends.filebased.FileBasedCache",
    "some.third_party.RedisClusterCache",
]


@pytest.mark.parametrize("backend", PER_PROCESS)
def test_per_process_cache_backends_are_flagged(backend):
    assert is_per_process_cache(backend)


@pytest.mark.parametrize("backend", SHARED)
def test_shared_cache_backends_are_not_flagged(backend):
    assert not is_per_process_cache(backend)


def _boot_settings(**overrides):
    """Import settings in a clean subprocess: the tripwires run at import time."""
    env = {
        "PATH": os.environ["PATH"],
        "DJANGO_SETTINGS_MODULE": "rcj_scoreboard.settings",
        "DEBUG": "0",
        "DJANGO_SECRET_KEY": "subprocess-check-not-a-real-key",
        "ALLOWED_HOSTS": "scores.example.org",
        "DATABASE_URL": "sqlite:///unused-by-this-check.sqlite3",
        **overrides,
    }
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup()"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        capture_output=True,
        text=True,
    )


def test_default_cache_refuses_to_boot_with_debug_false():
    result = _boot_settings()
    assert result.returncode != 0
    assert "not shared across worker processes" in result.stderr


def test_a_shared_cache_behind_a_proxy_with_trusted_hops_boots():
    """One boot (over a second): the accepted shape of the cache and proxy tripwires."""
    result = _boot_settings(
        CACHE_URL="dbcache://rcj_cache_table", USE_X_FORWARDED_PROTO="1", TRUSTED_PROXY_HOPS="1"
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "override",
    [
        {"DJANGO_SECRET_KEY": "change-me"},
        pytest.param(
            {"DATABASE_URL": "postgres://rcj:change-me@db:5432/rcj_scoreboard"},
            marks=pytest.mark.sweep,
        ),
        pytest.param({"EMAIL_HOST_PASSWORD": "Change-Me"}, marks=pytest.mark.sweep),
    ],
    ids=["secret-key", "database-password", "email-password"],
)
def test_placeholder_secret_refuses_to_boot(override):
    result = _boot_settings(CACHE_URL="dbcache://rcj_cache_table", **override)
    assert result.returncode != 0
    assert "'change-me' placeholder" in result.stderr


@pytest.mark.sweep
def test_a_per_process_cache_boots_when_allowed_explicitly():
    assert _boot_settings(ALLOW_PER_PROCESS_CACHE="1").returncode == 0


def test_proxy_without_trusted_hops_refuses_to_boot():
    """Behind the TLS proxy REMOTE_ADDR is the proxy, so 0 hops would put every client in
    one login bucket."""
    result = _boot_settings(
        CACHE_URL="dbcache://rcj_cache_table", USE_X_FORWARDED_PROTO="1", TRUSTED_PROXY_HOPS="0"
    )
    assert result.returncode != 0
    assert "TRUSTED_PROXY_HOPS is 0" in result.stderr


def test_request_size_limits_are_set_explicitly():
    """Not left to Django's defaults, so a change is a reviewed diff (see docs/deploy.md)."""
    import rcj_scoreboard.settings as module

    assert module.DATA_UPLOAD_MAX_MEMORY_SIZE == module.FILE_UPLOAD_MAX_MEMORY_SIZE == 2_621_440


DBCACHE = {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "rcj_cache_table"}


def test_database_cache_keeps_counters_for_their_window():
    config = keep_counters_for_their_window(DBCACHE)
    assert config["TIMEOUT"] == COUNTER_TIMEOUT >= 3600
    assert config["OPTIONS"]["MAX_ENTRIES"] == COUNTER_MAX_ENTRIES


def test_cache_url_options_still_win():
    explicit = {**DBCACHE, "TIMEOUT": 60, "OPTIONS": {"MAX_ENTRIES": 10, "CULL_FREQUENCY": 2}}
    assert keep_counters_for_their_window(explicit) == explicit


def test_other_cache_backends_are_unchanged():
    locmem = {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    assert keep_counters_for_their_window(locmem) == locmem


def _expires(table, key):
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT expires FROM {table} WHERE cache_key LIKE %s", [f"%{key}"])
        (value,) = cursor.fetchone()
    return value if timezone.is_aware(value) else timezone.make_aware(value, datetime.UTC)


@pytest.mark.django_db
def test_the_counter_cache_keeps_its_counters_for_the_hour_and_does_not_cull_a_live_one():
    """One real DatabaseCache table of the test database (creating it is the slow part).
    django-ratelimit adds a counter for its window, then ``incr``s it, and DatabaseCache.incr
    re-sets it with the default TIMEOUT: the plain default (300 s) shows the loss, the
    settings' options keep the hour. With the default MAX_ENTRIES (300) a burst of distinct
    clients culls live counters."""
    table = "test_counter_cache"
    call_command("createcachetable", table, verbosity=0)

    def options(config):
        return DatabaseCache(
            table, {k: v for k, v in config.items() if k in ("TIMEOUT", "OPTIONS")}
        )

    for config, keeps_the_hour in (
        (DBCACHE, False),
        (keep_counters_for_their_window(DBCACHE), True),
    ):
        key = f"site-{keeps_the_hour}"
        cache = options(config)
        cache.add(key, 1, 3600 + 5)
        cache.incr(key)
        left = (_expires(table, key) - timezone.now()).total_seconds()
        assert (left > 3500) is keeps_the_hour, f"keeps_the_hour={keeps_the_hour}"

    cache = options(keep_counters_for_their_window(DBCACHE))
    cache.add("a-site", 7, 3600)  # sorts first, so a cull would take it
    for i in range(400):
        cache.add(f"client-{i}", 1, 3600)
    assert cache.get("a-site") == 7, "a burst of clients culled a live counter"
