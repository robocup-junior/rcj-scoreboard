import pytest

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
