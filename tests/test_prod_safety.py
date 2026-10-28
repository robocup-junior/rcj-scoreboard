import os
import subprocess
import sys
from pathlib import Path

import pytest

from rcj_scoreboard.caches import is_per_process_cache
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


def test_shared_cache_boots_with_debug_false():
    assert _boot_settings(CACHE_URL="dbcache://rcj_cache_table").returncode == 0


def test_per_process_cache_can_be_allowed_explicitly():
    assert _boot_settings(ALLOW_PER_PROCESS_CACHE="1").returncode == 0


def test_proxy_without_trusted_hops_refuses_to_boot():
    """Behind the TLS proxy REMOTE_ADDR is the proxy, so 0 hops would put every client in
    one login bucket."""
    result = _boot_settings(
        CACHE_URL="dbcache://rcj_cache_table", USE_X_FORWARDED_PROTO="1", TRUSTED_PROXY_HOPS="0"
    )
    assert result.returncode != 0
    assert "TRUSTED_PROXY_HOPS is 0" in result.stderr


def test_proxy_with_trusted_hops_boots():
    result = _boot_settings(
        CACHE_URL="dbcache://rcj_cache_table", USE_X_FORWARDED_PROTO="1", TRUSTED_PROXY_HOPS="1"
    )
    assert result.returncode == 0, result.stderr


def test_request_size_limits_are_set_explicitly():
    """Not left to Django's defaults, so a change is a reviewed diff (see docs/deploy.md)."""
    import rcj_scoreboard.settings as module

    assert module.DATA_UPLOAD_MAX_MEMORY_SIZE == module.FILE_UPLOAD_MAX_MEMORY_SIZE == 2_621_440
