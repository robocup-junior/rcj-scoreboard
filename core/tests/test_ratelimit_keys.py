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
from django.test import RequestFactory, override_settings

from core.ratelimit import client_ip


@pytest.fixture
def rf():
    return RequestFactory()


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_missing_forwarded_for_falls_back_to_remote_addr(rf):
    request = rf.post("/accounts/login/", REMOTE_ADDR="10.0.0.9")
    assert client_ip("", request) == "10.0.0.9"


def _ipv6_key(rf, address):
    request = rf.post("/accounts/login/", REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR=address)
    return client_ip("", request)


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_ipv6_clients_are_grouped_by_slash_64(rf):
    assert _ipv6_key(rf, "2001:db8:0:1::1") == _ipv6_key(rf, "2001:db8:0:1:ffff::9")
    assert _ipv6_key(rf, "2001:db8:0:1::1") != _ipv6_key(rf, "2001:db8:0:2::1")


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_unparseable_forwarded_entry_is_used_verbatim_not_a_500(rf):
    assert _ipv6_key(rf, "not-an-ip") == "not-an-ip"
