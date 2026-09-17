"""The settings tripwire itself runs at import time; its host helper is tested here."""

import pytest

from rcj_scoreboard.hosts import is_loopback_host


@pytest.mark.parametrize(
    "host, loopback",
    [
        ("localhost", True),
        ("LOCALHOST", True),
        ("localhost.", True),
        (".localhost", True),
        ("*.localhost", True),
        ("127.0.0.1", True),
        ("127.0.0.2", True),
        ("127.255.255.254", True),
        ("::1", True),
        ("[::1]", True),
        ("prod.example.com", False),
        ("web", False),
        ("rcj.org", False),
        ("0.0.0.0", False),
        ("10.0.0.1", False),
        ("192.168.1.1", False),
        ("2001:db8::1", False),
    ],
)
def test_is_loopback_host(host, loopback):
    assert is_loopback_host(host) is loopback
