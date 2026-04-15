"""Regression tests for the production-safety tripwires in settings.

These tests exercise the `_is_loopback_host` helper directly to lock
in its behavior against Codex's Round 3 finding that the earlier
exact-match tripwire missed localhost-class aliases (`.localhost`,
`[::1]`, `127.0.0.2`, etc.). The tripwire itself runs at
settings-import time so we can't meaningfully re-test it here without
subprocess isolation; exercising the helper is the practical next
best thing.
"""

import pytest

from rcj_scoreboard.settings import _is_loopback_host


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
    assert _is_loopback_host(host), f"{host!r} should be flagged as loopback"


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
    assert not _is_loopback_host(host), f"{host!r} should not be flagged as loopback"
