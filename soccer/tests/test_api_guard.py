"""The shared rate-limit + capability-token guard in front of both referee API endpoints.

The referee app parses these exact bodies, so they are pinned byte-for-byte.
"""

import pytest
from django.core.cache import cache
from django.urls import reverse

from soccer.api.views import MatchDetailAPIView, MatchResultAPIView
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.world import module_world

pytestmark = pytest.mark.django_db

RATE_LIMITED = b'{"ok": false, "reason": "rate_limited"}'
UNAUTHORIZED = b'{"ok": false, "reason": "unauthorized"}'

ENDPOINTS = [
    pytest.param("get", "soccer_api:match_detail", MatchDetailAPIView, id="detail"),
    pytest.param("post", "soccer_api:match_result", MatchResultAPIView, id="result"),
]


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


def _mint():
    return mint_scorer_token(MatchFactory())[1]


raw_token = module_world(_mint)


def _assert_body(resp, status, content):
    assert resp.status_code == status
    assert resp["Content-Type"] == "application/json"
    assert resp.content == content


def _call(client, method, url_name, **headers):
    return getattr(client, method)(reverse(url_name), **headers)


@pytest.mark.parametrize(("method", "url_name", "view"), ENDPOINTS)
def test_missing_credentials_are_unauthorized(client, method, url_name, view):
    _assert_body(_call(client, method, url_name), 401, UNAUTHORIZED)


@pytest.mark.parametrize(("method", "url_name", "view"), ENDPOINTS)
def test_unknown_token_is_unauthorized(client, method, url_name, view):
    resp = _call(client, method, url_name, HTTP_AUTHORIZATION="Bearer nope.nope")
    _assert_body(resp, 401, UNAUTHORIZED)


@pytest.mark.sweep
@pytest.mark.parametrize(("method", "url_name", "view"), ENDPOINTS)
def test_rate_limit_wins_over_a_valid_token(rf, raw_token, method, url_name, view):
    request = getattr(rf, method)(reverse(url_name), HTTP_AUTHORIZATION=f"Bearer {raw_token}")
    request.limited = True  # what an earlier tripped @ratelimit leaves on the request
    _assert_body(view.as_view()(request), 429, RATE_LIMITED)


@pytest.mark.parametrize(("method", "url_name", "view"), ENDPOINTS)
def test_rate_limit_wins_over_missing_credentials(rf, method, url_name, view):
    request = getattr(rf, method)(reverse(url_name))
    request.limited = True
    _assert_body(view.as_view()(request), 429, RATE_LIMITED)


@pytest.mark.parametrize(("method", "url_name", "view"), ENDPOINTS)
def test_valid_token_passes_the_guard(client, raw_token, method, url_name, view):
    resp = _call(client, method, url_name, HTTP_AUTHORIZATION=f"Bearer {raw_token}")
    # Detail answers 200; result rejects the empty body only after authenticating.
    assert resp.status_code == {"get": 200, "post": 422}[method]
    assert resp.json()["ok"] is (method == "get")
