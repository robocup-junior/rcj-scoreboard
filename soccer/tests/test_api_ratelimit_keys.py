"""Tests for the referee-API rate-limit key callable.

The API limits were `key="ip"`, which behind the production reverse
proxy collapsed to a single bucket: 120 requests/hour shared across
every referee phone at a competition. Since the API is credential-based
(`Authorization: Bearer <selector>.<secret>`), the honest bucket is the
credential itself — one allowance per minted token, i.e. per referee per
match — with an IP bucket only for callers that present no usable
credential.
"""

import pytest
from django.test import RequestFactory, override_settings

from soccer.api.ratelimit import capability_token_key


@pytest.fixture
def rf():
    return RequestFactory()


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_buckets_by_token_selector(rf):
    request = rf.get(
        "/api/v1/soccer/match/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_AUTHORIZATION="Bearer abc123.thesecretpart",
    )
    assert capability_token_key("", request) == "tok:abc123"


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_two_tokens_from_one_nat_address_get_separate_buckets(rf):
    """The failure this whole change exists to prevent: a venue behind
    one NAT/proxy address must not exhaust a shared allowance."""
    common = {"REMOTE_ADDR": "10.0.0.9"}
    first = rf.get("/api/v1/soccer/match/", HTTP_AUTHORIZATION="Bearer refA.secret", **common)
    second = rf.get("/api/v1/soccer/match/", HTTP_AUTHORIZATION="Bearer refB.secret", **common)
    assert capability_token_key("", first) != capability_token_key("", second)


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_key_never_includes_the_secret(rf):
    """The bucket key reaches the cache backend and can surface in logs,
    so only the non-secret selector half may appear in it."""
    request = rf.get(
        "/api/v1/soccer/match/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_AUTHORIZATION="Bearer abc123.thesecretpart",
    )
    assert "thesecretpart" not in capability_token_key("", request)


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_falls_back_to_ip_without_a_token(rf):
    request = rf.get("/api/v1/soccer/match/", REMOTE_ADDR="10.0.0.9")
    assert capability_token_key("", request) == "ip:10.0.0.9"


@override_settings(TRUSTED_PROXY_HOPS=1)
def test_fallback_respects_trusted_proxy_hops(rf):
    """The unauthenticated bucket must use the same real-client
    resolution as everything else, not REMOTE_ADDR."""
    request = rf.get(
        "/api/v1/soccer/match/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_X_FORWARDED_FOR="203.0.113.7",
    )
    assert capability_token_key("", request) == "ip:203.0.113.7"


@override_settings(TRUSTED_PROXY_HOPS=0)
@pytest.mark.parametrize(
    "header",
    [
        "Basic abc123.secret",  # wrong scheme
        "Bearer ",  # no credential
        "Bearer nodotseparator",  # not selector.secret
        "Bearer .secretonly",  # empty selector
        "Bearer selectoronly.",  # empty secret
    ],
)
def test_falls_back_on_malformed_credentials(rf, header):
    request = rf.get(
        "/api/v1/soccer/match/",
        REMOTE_ADDR="10.0.0.9",
        HTTP_AUTHORIZATION=header,
    )
    assert capability_token_key("", request) == "ip:10.0.0.9"
