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

from core.ratelimit import client_ip, socket_client_ip


@pytest.fixture
def rf():
    return RequestFactory()


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=0)
def test_untrusted_by_default_ignores_forwarded_for(rf):
    """With no trusted proxies configured, X-Forwarded-For is attacker
    input and must not influence the bucket."""
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="1.2.3.4",
    )
    assert client_ip("", request) == "10.0.0.9"


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=1)
def test_one_trusted_hop_uses_last_forwarded_entry(rf):
    """One proxy appends the address it accepted the connection from,
    so the real client is the right-most entry."""
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="203.0.113.7",
    )
    assert client_ip("", request) == "203.0.113.7"


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=1)
def test_one_trusted_hop_ignores_client_supplied_prefix(rf):
    """A client that sends its own X-Forwarded-For gets it appended to,
    not replaced. Only the right-most hop is proxy-written and trusted;
    everything left of it is forged."""
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="1.1.1.1, 2.2.2.2, 203.0.113.7",
    )
    assert client_ip("", request) == "203.0.113.7"


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=2)
def test_two_trusted_hops_walks_back_two_entries(rf):
    """CDN -> nginx -> app: the CDN records the client, nginx appends
    the CDN. The client is then the second entry from the right."""
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="203.0.113.7, 198.51.100.2",
    )
    assert client_ip("", request) == "203.0.113.7"


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=1)
def test_missing_forwarded_for_falls_back_to_remote_addr(rf):
    request = rf.post("/accounts/login/", REMOTE_ADDR="10.0.0.9")
    assert client_ip("", request) == "10.0.0.9"


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=2)
def test_forwarded_for_shorter_than_hop_count_fails_closed(rf):
    """Fewer entries than configured hops means the header did not come
    through the expected chain. Taking the left-most entry anyway would
    hand the bucket key straight to the caller, so fall back instead."""
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="1.2.3.4",
    )
    assert client_ip("", request) == "10.0.0.9"


@pytest.mark.sweep
@override_settings(TRUSTED_PROXY_HOPS=1)
def test_forwarded_for_entries_are_stripped(rf):
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="1.1.1.1,   203.0.113.7   ",
    )
    assert client_ip("", request) == "203.0.113.7"


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_blank_forwarded_for_falls_back_to_remote_addr(rf):
    request = rf.post(
        "/accounts/login/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="   ,  ",
    )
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


_FORGED, _REAL = (b"x-forwarded-for", b"1.2.3.4"), (b"X-Forwarded-For", b"203.0.113.7")


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("hops", "client", "headers", "address"),
    [
        (0, ("10.0.0.9", 50000), [_REAL], "10.0.0.9"),
        # The proxy's header comes after the one the client sent itself.
        (1, ("10.0.0.9", 50000), [_FORGED, _REAL], "203.0.113.7"),
        (1, ("10.0.0.9", 50000), [(b"x_forwarded_for", b"1.2.3.4")], "10.0.0.9"),
        (1, None, [], "unknown"),
    ],
)
def test_a_websocket_has_the_address_its_request_would_have(hops, client, headers, address):
    """A WebSocket's handshake never reaches Django, so its address is read from the ASGI
    scope by the same rules."""
    with override_settings(TRUSTED_PROXY_HOPS=hops):
        assert socket_client_ip({"client": client, "headers": headers}) == address
