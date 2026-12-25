"""Tests for the django-ratelimit key callables in core/ratelimit.py.

Background: every rate limit in the app used `key="ip"`, which
django-ratelimit resolves to `REMOTE_ADDR`. Behind the TLS-terminating
reverse proxy the production stack documents, that is the *proxy's*
address on every request, so all callers shared one bucket: the 120/h
API limit was 120 requests per hour across every referee phone at the
event, and an attacker rotating source IPs was unaffected either way.

These tests pin the replacement: an explicitly opt-in, hop-counted
X-Forwarded-For reader (mirroring how `USE_X_FORWARDED_PROTO` gates
`SECURE_PROXY_SSL_HEADER` in settings) that fails closed to
`REMOTE_ADDR` whenever the header cannot be trusted to contain the real
client at the configured position.
"""

import pytest
from django.test import override_settings

from core.ratelimit import client_ip


@pytest.mark.sweep
@pytest.mark.parametrize(
    "hops, forwarded, ip",
    [
        # With no trusted proxies configured, X-Forwarded-For is attacker input and must not
        # influence the bucket.
        pytest.param(0, "1.2.3.4", "10.0.0.9", id="untrusted by default"),
        # CDN -> nginx -> app: the CDN records the client, nginx appends the CDN. The client is
        # then the second entry from the right.
        pytest.param(2, "203.0.113.7, 198.51.100.2", "203.0.113.7", id="two trusted hops"),
        # Fewer entries than configured hops means the header did not come through the expected
        # chain. Taking the left-most entry anyway would hand the bucket key straight to the
        # caller, so fall back instead.
        pytest.param(2, "1.2.3.4", "10.0.0.9", id="shorter than the hop count"),
        # Only the right-most hop is written by the proxy; a client forges what is left of it.
        pytest.param(1, "1.1.1.1,  2.2.2.2,   203.0.113.7   ", "203.0.113.7", id="stripped"),
    ],
)
def test_the_client_is_the_entry_the_trusted_hops_vouch_for(rf, hops, forwarded, ip):
    request = rf.post("/accounts/login/", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR=forwarded)
    with override_settings(TRUSTED_PROXY_HOPS=hops):
        assert client_ip("", request) == ip


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_blank_forwarded_for_falls_back_to_remote_addr(rf):
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="   ,  ",
    )
    assert client_ip("", request) == "10.0.0.9"
    request = rf.post("/accounts/login/", REMOTE_ADDR="10.0.0.9")  # no header at all
    assert client_ip("", request) == "10.0.0.9"


def _ipv6_key(rf, address):
    request = rf.post("/accounts/login/", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR=address)
    return client_ip("", request)


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=1)
def test_ipv6_clients_are_grouped_by_slash_64(rf):
    assert _ipv6_key(rf, "2001:db8:0:1::1") == _ipv6_key(rf, "2001:db8:0:1:ffff::9")
    assert _ipv6_key(rf, "2001:db8:0:1::1") != _ipv6_key(rf, "2001:db8:0:2::1")


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_unparseable_forwarded_entry_is_used_verbatim_not_a_500(rf):
    assert _ipv6_key(rf, "not-an-ip") == "not-an-ip"


@pytest.mark.sweep
def test_missing_remote_addr_yields_stable_sentinel(rf):
    """RequestFactory always sets REMOTE_ADDR, but a misconfigured proxy
    can strip it. Return a constant rather than None so django-ratelimit
    still gets a hashable key instead of raising."""
    request = rf.post("/accounts/login/")
    del request.META["REMOTE_ADDR"]
    assert client_ip("", request) == "unknown"
