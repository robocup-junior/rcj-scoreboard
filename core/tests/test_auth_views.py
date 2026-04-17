"""Tests for the magic-link auth flow (§10.1)."""

import time

import pytest
from django.conf import settings
from django.core import mail
from sesame.utils import get_query_string

from core.auth_views import LOGIN_CHALLENGE_COOKIE
from core.tests.factories import UserFactory


@pytest.fixture(autouse=True)
def _clear_ratelimit_cache():
    """django-ratelimit stores counters in Django's default cache. Clear
    it between tests so one test's POSTs don't accidentally block the
    next test's POSTs."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


LOGIN_URL = "/accounts/login/"
SENT_URL = "/accounts/login/sent/"
VERIFY_URL = "/accounts/login/verify/"
LOGOUT_URL = "/accounts/logout/"


# ---------------------------------------------------------------------------
# GET / form render
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_login_form_renders(client):
    response = client.get(LOGIN_URL)
    assert response.status_code == 200
    assert b'name="email"' in response.content
    assert b"csrfmiddlewaretoken" in response.content


# ---------------------------------------------------------------------------
# POST / happy path — email send + challenge cookie
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_post_sends_email_and_sets_challenge_cookie(client):
    user = UserFactory(email="member@example.test")
    response = client.post(LOGIN_URL, {"email": user.email})
    assert response.status_code == 302
    assert response["Location"] == SENT_URL

    # Cookie set, HttpOnly, 1-hour lifetime.
    cookie = response.cookies[LOGIN_CHALLENGE_COOKIE]
    assert cookie.value
    assert cookie["httponly"]
    assert cookie["max-age"] == settings.SESAME_MAX_AGE

    # Mail sent, link carries the same challenge as the cookie.
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [user.email]
    assert "login/verify" in message.body
    assert f"challenge={cookie.value}" in message.body


@pytest.mark.django_db
def test_post_email_is_lowercased_for_lookup(client):
    user = UserFactory(email="mixed@example.test")
    # Form value mixed-case; model lowercases on save so the lookup
    # must match.
    response = client.post(LOGIN_URL, {"email": "MIXED@Example.Test"})
    assert response.status_code == 302
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [user.email]


@pytest.mark.django_db
def test_sent_page_is_generic(client):
    response = client.get(SENT_URL)
    assert response.status_code == 200
    # No email address echoed back — generic message only.
    assert b"a login link has been sent" in response.content


# ---------------------------------------------------------------------------
# Enumeration safety — identical response for existing vs new email
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_enumeration_safe_response_equal_for_existing_and_new_email(client):
    """§10.1 requires identical responses regardless of whether the
    email exists. The landing URL, the status code, and the fact that
    a cookie + mail are produced must all match."""
    UserFactory(email="exists@example.test")

    existing = client.post(LOGIN_URL, {"email": "exists@example.test"})
    from django.core.cache import cache

    cache.clear()  # reset per-email rate limit counter between the two calls

    new = client.post(LOGIN_URL, {"email": "brand-new@example.test"})

    assert existing.status_code == new.status_code == 302
    assert existing["Location"] == new["Location"]
    assert (LOGIN_CHALLENGE_COOKIE in existing.cookies) == (LOGIN_CHALLENGE_COOKIE in new.cookies)
    assert len(mail.outbox) == 2


@pytest.mark.django_db
def test_unknown_email_creates_shell_user(client):
    """Spec calls this out: always go through get_or_create to equalise
    the lookup-vs-insert timing. The side effect is a shell user with
    no memberships — harmless, and explicitly intended."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    assert not User.objects.filter(email="brand-new@example.test").exists()
    client.post(LOGIN_URL, {"email": "brand-new@example.test"})
    assert User.objects.filter(email="brand-new@example.test").exists()


# ---------------------------------------------------------------------------
# Verify — challenge cookie binding
# ---------------------------------------------------------------------------


def _magic_link_query(user, challenge):
    """Build the `?token=…&challenge=…` tail for a given user + nonce."""
    return f"{get_query_string(user)}&challenge={challenge}"


@pytest.mark.django_db
def test_verify_with_matching_challenge_logs_in(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = client.cookies[LOGIN_CHALLENGE_COOKIE].value

    response = client.get(VERIFY_URL + _magic_link_query(user, challenge))
    assert response.status_code == 302
    assert response["Location"] == settings.LOGIN_REDIRECT_URL
    assert int(client.session["_auth_user_id"]) == user.pk


@pytest.mark.django_db
def test_verify_with_mismatched_challenge_rejected(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    # Simulate the magic link being forwarded to a different browser:
    # keep the token but drop the real cookie and send a bogus one.
    real_cookie = client.cookies[LOGIN_CHALLENGE_COOKIE].value
    client.cookies.pop(LOGIN_CHALLENGE_COOKIE)
    client.cookies[LOGIN_CHALLENGE_COOKIE] = "attacker-supplied-nonce"

    response = client.get(VERIFY_URL + _magic_link_query(user, real_cookie))
    assert response.status_code == 400
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_verify_without_cookie_rejected(client):
    """The cross-device steal case: attacker has the URL but no cookie."""
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = client.cookies[LOGIN_CHALLENGE_COOKIE].value
    client.cookies.clear()

    response = client.get(VERIFY_URL + _magic_link_query(user, challenge))
    assert response.status_code == 400
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_verify_token_is_one_time(client):
    """SESAME_ONE_TIME=True — a second verify attempt with the same
    token must fail even from the same browser."""
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = client.cookies[LOGIN_CHALLENGE_COOKIE].value
    query = _magic_link_query(user, challenge)

    first = client.get(VERIFY_URL + query)
    assert first.status_code == 302
    # Log out so the second request runs as anonymous.
    client.cookies.clear()
    # Re-arm the cookie (an attacker who somehow captured it) but the
    # token itself is invalidated.
    client.cookies[LOGIN_CHALLENGE_COOKIE] = challenge

    second = client.get(VERIFY_URL + query)
    assert second.status_code == 400


@pytest.mark.django_db
def test_verify_clears_challenge_cookie_on_success(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = client.cookies[LOGIN_CHALLENGE_COOKIE].value

    response = client.get(VERIFY_URL + _magic_link_query(user, challenge))
    assert response.status_code == 302
    # Django sets max-age=0 on delete_cookie; cookie is effectively gone.
    deleted = response.cookies[LOGIN_CHALLENGE_COOKIE]
    assert deleted["max-age"] == 0


# ---------------------------------------------------------------------------
# Rate limits — 20/hour per IP, 5/hour per email
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_rate_limit_per_ip_returns_429(client):
    # Vary emails so the per-email limit (5/h) doesn't trip first.
    for i in range(20):
        r = client.post(LOGIN_URL, {"email": f"user{i}@example.test"})
        assert r.status_code == 302
    blocked = client.post(LOGIN_URL, {"email": "user20@example.test"})
    assert blocked.status_code == 429


@pytest.mark.django_db
def test_rate_limit_per_email_returns_429(client):
    email = "target@example.test"
    for _ in range(5):
        r = client.post(LOGIN_URL, {"email": email})
        assert r.status_code == 302
    blocked = client.post(LOGIN_URL, {"email": email})
    assert blocked.status_code == 429


# ---------------------------------------------------------------------------
# Timing parity — existing vs new email must be within a tight bound
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_post_timing_parity_between_existing_and_new_email(client):
    """The constant-time path (always get_or_create + always hash a
    dummy) should make the two branches indistinguishable at a coarse
    scale. 3x tolerance absorbs CI noise but catches e.g. "skip the
    hash entirely on the existing-user path" regressions."""
    UserFactory(email="existing@example.test")

    def timed(email):
        from django.core.cache import cache

        cache.clear()
        start = time.perf_counter()
        client.post(LOGIN_URL, {"email": email})
        return time.perf_counter() - start

    # Warm-up both paths to dodge first-call fixed costs.
    timed("existing@example.test")
    timed("warmup-new@example.test")

    existing_t = min(timed("existing@example.test") for _ in range(3))
    new_t = min(timed(f"timing-{i}@example.test") for i in range(3))

    ratio = max(existing_t, new_t) / min(existing_t, new_t)
    assert ratio < 3.0, f"timing parity ratio {ratio:.2f} exceeds 3x"


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_logout_clears_session(client):
    user = UserFactory()
    client.force_login(user)
    assert "_auth_user_id" in client.session

    response = client.post(LOGOUT_URL)
    assert response.status_code == 302
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_logout_rejects_get(client):
    """Logout must be POST to avoid drive-by CSRF via <img src=logout>."""
    response = client.get(LOGOUT_URL)
    assert response.status_code == 405
