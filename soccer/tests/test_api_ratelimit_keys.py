"""Tests for the referee-API rate-limit key callable.

The API limits were `key="ip"`, which behind the production reverse
proxy collapsed to a single bucket: 120 requests/hour shared across
every referee phone at a competition. Since the API is credential-based
(`Authorization: Bearer <selector>.<secret>`), the honest bucket is the
credential itself — one allowance per minted token, i.e. per referee per
match — with an IP bucket only for callers that present no *verified*
credential. Verification matters: the key callable runs before
authentication, so an unverified selector would let a caller rotate
selectors to mint fresh buckets, or spend a real token's bucket by
pairing its public selector with a wrong secret.
"""

import datetime as dt

import pytest
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django_ratelimit.decorators import ratelimit

from core.ratelimit import client_ip
from core.tests.factories import UserFactory
from soccer.api.ratelimit import capability_token_key
from soccer.models import MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def rf():
    return RequestFactory()


def _mint():
    """A live token; the key callable checks identity, not permissions."""
    return MatchCapabilityToken.mint(
        match=MatchFactory(), created_by=UserFactory(), ttl=dt.timedelta(hours=3)
    )


def _req(rf, raw, **extra):
    extra.setdefault("REMOTE_ADDR", "10.0.0.9")
    return rf.get("/api/v1/soccer/match/", HTTP_AUTHORIZATION=f"Bearer {raw}", **extra)


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_buckets_by_token_selector(rf):
    token, raw = _mint()
    assert capability_token_key("", _req(rf, raw)) == f"tok:{token.selector}"


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_two_tokens_from_one_nat_address_get_separate_buckets(rf):
    """The failure this whole change exists to prevent: a field behind
    one NAT/proxy address must not exhaust a shared allowance."""
    _, raw_a = _mint()
    _, raw_b = _mint()
    assert capability_token_key("", _req(rf, raw_a)) != capability_token_key("", _req(rf, raw_b))


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_key_never_includes_the_secret(rf):
    """The bucket key reaches the cache backend and can surface in logs,
    so only the non-secret selector half may appear in it."""
    _, raw = _mint()
    secret = raw.partition(".")[2]
    assert secret not in capability_token_key("", _req(rf, raw))


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_unknown_selector_falls_back_to_ip(rf):
    """Rotating made-up selectors must not mint fresh buckets — every
    unverified caller from one address shares that address's bucket."""
    first = capability_token_key("", _req(rf, "madeup1.secret"))
    second = capability_token_key("", _req(rf, "madeup2.secret"))
    assert first == second == "ip:10.0.0.9"


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_wrong_secret_cannot_spend_a_real_tokens_bucket(rf):
    """Selectors are public (they travel in links), so a guessed
    selector with a wrong secret must not drain the real bucket."""
    token, _raw = _mint()
    key = capability_token_key("", _req(rf, f"{token.selector}.wrongsecret"))
    assert key == "ip:10.0.0.9"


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


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_no_token_lookup_once_the_address_limit_has_tripped(rf, django_assert_num_queries):
    _, raw = _mint()
    request = _req(rf, raw)
    request.limited = True
    with django_assert_num_queries(0):
        assert capability_token_key("", request) == "ip:10.0.0.9"


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_outer_address_limit_stops_forged_selectors_reaching_the_database(
    rf, django_assert_num_queries
):
    cache.clear()

    @ratelimit(key=client_ip, rate="1/h", method="GET", block=False)
    @ratelimit(key=capability_token_key, rate="120/h", method="GET", block=False)
    def view(request):
        return HttpResponse(status=429 if request.limited else 200)

    forged = "Bearer forgedselector.forgedsecret"
    with django_assert_num_queries(1):
        first = view(rf.get("/x/", HTTP_AUTHORIZATION=forged, REMOTE_ADDR="192.0.2.77"))
    with django_assert_num_queries(0):
        second = view(rf.get("/x/", HTTP_AUTHORIZATION=forged, REMOTE_ADDR="192.0.2.77"))
    assert (first.status_code, second.status_code) == (200, 429)
