"""Tests for the magic-link auth flow (§10.1)."""

import time

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core import mail
from django.test import override_settings
from sesame.utils import get_query_string

from core.auth_views import SESSION_CHALLENGE_KEY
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


def _session_challenge(client):
    """Pull the current challenge out of the session backend. The test
    client's ``client.session`` property gives direct access."""
    return client.session.get(SESSION_CHALLENGE_KEY)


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
# POST / happy path — email send + session-stored challenge
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_post_sends_email_and_stores_challenge_in_session(client):
    user = UserFactory(email="member@example.test")
    response = client.post(LOGIN_URL, {"email": user.email})
    assert response.status_code == 302
    assert response["Location"] == SENT_URL

    challenge = _session_challenge(client)
    assert challenge  # nonce present in the session backend

    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [user.email]
    assert "login/verify" in message.body
    assert f"challenge={challenge}" in message.body


@pytest.mark.django_db
def test_post_mixed_case_email_is_normalised(client):
    user = UserFactory(email="mixed@example.test")
    response = client.post(LOGIN_URL, {"email": "MIXED@Example.Test"})
    assert response.status_code == 302
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [user.email]


@pytest.mark.django_db
def test_post_finds_user_stored_with_unnormalised_casing(client):
    """Belt-and-braces: even if a row slipped in with mixed-case email
    (manual admin insert, legacy import), the case-insensitive lookup
    still resolves it — so login is not silently broken for that user."""
    User = UserFactory._meta.model
    # Bypass save() (which lowercases) by going straight to SQL.
    User.objects.filter(pk=UserFactory().pk).update(email="MixedCase@Example.Test")

    response = client.post(LOGIN_URL, {"email": "mixedcase@example.test"})
    assert response.status_code == 302
    assert len(mail.outbox) == 1
    # Recipient uses the normalised form the form supplied; the server
    # does not create a duplicate row (the iexact lookup found the
    # pre-existing one — we can verify by counting matching users).
    assert User.objects.filter(email__iexact="mixedcase@example.test").count() == 1


@pytest.mark.django_db
def test_sent_page_is_generic(client):
    response = client.get(SENT_URL)
    assert response.status_code == 200
    assert b"a login link has been sent" in response.content


# ---------------------------------------------------------------------------
# Enumeration safety — identical response for existing, new, empty, invalid
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_enumeration_safe_response_equal_for_existing_and_new_email(client):
    UserFactory(email="exists@example.test")

    existing = client.post(LOGIN_URL, {"email": "exists@example.test"})
    from django.core.cache import cache

    cache.clear()  # reset per-email rate-limit between the two calls

    new = client.post(LOGIN_URL, {"email": "brand-new@example.test"})

    assert existing.status_code == new.status_code == 302
    assert existing["Location"] == new["Location"]
    assert len(mail.outbox) == 2


@pytest.mark.django_db
def test_empty_email_post_returns_generic_response_without_mail(client):
    """An empty or missing email field must land on the same generic
    page as a valid email — distinguishing the two would let an
    attacker probe for "did you accept my payload as an email?"."""
    response = client.post(LOGIN_URL, {"email": ""})
    assert response.status_code == 302
    assert response["Location"] == SENT_URL
    assert len(mail.outbox) == 0
    assert _session_challenge(client) is None


@pytest.mark.django_db
def test_malformed_email_post_returns_generic_response_without_mail(client):
    """Header-injection-shaped inputs (CR/LF in the email) must be
    rejected by EmailValidator upstream of send_mail, producing the
    generic 302 — never a 500."""
    response = client.post(LOGIN_URL, {"email": "victim@example.test\r\nBcc: attacker@evil"})
    assert response.status_code == 302
    assert response["Location"] == SENT_URL
    assert len(mail.outbox) == 0


@pytest.mark.django_db
def test_new_email_creates_shell_user(client):
    """Documented side effect of the constant-time path (§10.1)."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    assert not User.objects.filter(email="brand-new@example.test").exists()
    client.post(LOGIN_URL, {"email": "brand-new@example.test"})
    assert User.objects.filter(email="brand-new@example.test").exists()


@pytest.mark.django_db
def test_concurrent_create_race_returns_generic_302(client, monkeypatch):
    """Simulate two concurrent POSTs for the same brand-new email: an
    earlier request already inserted the row, but our request's
    `filter().first()` missed it (race window). The view's `create_user`
    then collides on `core_user_email_ci_uniq`; the except branch must
    refetch and return a generic 302 instead of a 500."""
    from django.contrib.auth import get_user_model
    from django.db import IntegrityError

    User = get_user_model()
    email = "race@example.test"

    # Pre-seed the row — stands in for the winning concurrent POST.
    User.objects.create_user(email=email)

    # Force create_user to raise exactly once with the integrity error
    # the unique constraint would produce. This guarantees the except
    # branch runs; asserting the exception was raised is what proves
    # the branch actually executed (vs the test passing silently
    # because the initial lookup happened to find the user).
    create_calls = {"n": 0}

    def exploding_create_user(**kwargs):
        create_calls["n"] += 1
        raise IntegrityError("simulated race on core_user_email_ci_uniq")

    monkeypatch.setattr(User.objects, "create_user", exploding_create_user)

    # Also force the view's initial filter lookup to miss (the race
    # window) while leaving the except-branch refetch intact.
    original_filter = User.objects.filter
    filter_miss_fired = [False]

    def racy_filter(*args, **kwargs):
        if not filter_miss_fired[0] and kwargs == {"email__iexact": email}:
            filter_miss_fired[0] = True
            return User.objects.none()
        return original_filter(*args, **kwargs)

    monkeypatch.setattr(User.objects, "filter", racy_filter)

    response = client.post(LOGIN_URL, {"email": email})
    assert response.status_code == 302
    assert response["Location"] == SENT_URL
    assert User.objects.filter(email__iexact=email).count() == 1
    # Branch-coverage asserts: BOTH the create attempt AND the initial
    # lookup miss must have fired. If either is False the test passed
    # for the wrong reason.
    assert create_calls["n"] == 1
    assert filter_miss_fired[0] is True


@pytest.mark.django_db
def test_smtp_failure_returns_generic_302_not_500(client, monkeypatch):
    """A dead SMTP backend must not produce a 500 — that would both
    break enumeration safety and leak mail-infrastructure state. The
    view swallows send_mail exceptions and returns the generic 302.
    """
    import smtplib

    def dead_send_mail(*_args, **_kwargs):
        raise smtplib.SMTPConnectError(421, b"simulated outage")

    monkeypatch.setattr("core.auth_views.send_mail", dead_send_mail)

    response = client.post(LOGIN_URL, {"email": "smtp-down@example.test"})
    assert response.status_code == 302
    assert response["Location"] == SENT_URL
    # No challenge was stashed since the send failed → verify path will
    # reject any link the attacker claims to have.
    assert _session_challenge(client) is None


@pytest.mark.django_db
def test_new_shell_user_has_unusable_password(client):
    """Spec §10.1: no passwords in v1. Shell users created on first
    sight of a brand-new email must not be password-loginable."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    client.post(LOGIN_URL, {"email": "no-password@example.test"})
    user = User.objects.get(email__iexact="no-password@example.test")
    assert not user.has_usable_password()


# ---------------------------------------------------------------------------
# Verify — challenge binding via Django session
# ---------------------------------------------------------------------------


def _magic_link_query(user, challenge):
    return f"{get_query_string(user)}&challenge={challenge}"


@pytest.mark.django_db
def test_verify_with_matching_challenge_logs_in(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = _session_challenge(client)

    response = client.get(VERIFY_URL + _magic_link_query(user, challenge))
    assert response.status_code == 302
    assert response["Location"] == settings.LOGIN_REDIRECT_URL
    assert int(client.session["_auth_user_id"]) == user.pk


@pytest.mark.django_db
def test_verify_with_mismatched_challenge_rejected(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    real_challenge = _session_challenge(client)

    # Attacker replays the URL but uses a bogus challenge value — even
    # though they have the real token, the URL nonce won't match the
    # server-side session state.
    response = client.get(VERIFY_URL + _magic_link_query(user, "attacker-supplied"))
    assert response.status_code == 400
    assert "_auth_user_id" not in client.session
    # Session challenge was popped by the failed verify → retry with
    # the real value also fails (one-time nonce semantics).
    retry = client.get(VERIFY_URL + _magic_link_query(user, real_challenge))
    assert retry.status_code == 400


@pytest.mark.django_db
def test_verify_in_different_browser_is_rejected(client):
    """Simulate a forwarded link: the same token + challenge-query are
    replayed from a browser that never POSTed the form, so has no
    matching session data."""
    import django.test

    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = _session_challenge(client)

    attacker = django.test.Client()  # fresh session, no login_challenge
    response = attacker.get(VERIFY_URL + _magic_link_query(user, challenge))
    assert response.status_code == 400
    assert "_auth_user_id" not in attacker.session


@pytest.mark.django_db
def test_verify_token_is_one_time(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = _session_challenge(client)
    query = _magic_link_query(user, challenge)

    first = client.get(VERIFY_URL + query)
    assert first.status_code == 302

    # Second attempt: session was rotated by login() and the challenge
    # was already popped — both layers must reject.
    second = client.get(VERIFY_URL + query)
    assert second.status_code == 400


@pytest.mark.django_db
def test_verify_clears_session_challenge(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    challenge = _session_challenge(client)
    assert challenge is not None

    client.get(VERIFY_URL + _magic_link_query(user, challenge))
    # Session was rotated on login(); either it's a new empty session or
    # the challenge was popped pre-login — in both cases, gone.
    assert _session_challenge(client) is None


@pytest.mark.django_db
def test_verify_rotates_session_key(client):
    """Django's login() cycles the session key — session-fixation
    defence. Make sure the auth flow does not break that guarantee."""
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    pre_key = client.session.session_key
    challenge = _session_challenge(client)

    response = client.get(VERIFY_URL + _magic_link_query(user, challenge))
    assert response.status_code == 302
    assert client.session.session_key != pre_key
    # Pre-rotation session row is actually deleted from the store.
    assert not Session.objects.filter(session_key=pre_key).exists()


# ---------------------------------------------------------------------------
# Rate limits — 20/hour per IP, 5/hour per normalised email
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_rate_limit_per_ip_returns_429(client):
    for i in range(20):
        r = client.post(LOGIN_URL, {"email": f"user{i}@example.test"})
        assert r.status_code == 302
    blocked = client.post(LOGIN_URL, {"email": "user20@example.test"})
    assert blocked.status_code == 429


# Hashing dominates each POST (the view hashes a dummy for timing
# parity), and these two tests need ~20 of them to exhaust a bucket.
_FAST_HASHER = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def _exhaust_ip_bucket(client, forwarded_for, prefix):
    """Spend the full 20/h IP allowance, asserting each POST is accepted."""
    for i in range(20):
        response = client.post(
            LOGIN_URL,
            {"email": f"{prefix}{i}@example.test"},
            HTTP_X_FORWARDED_FOR=forwarded_for,
        )
        assert response.status_code == 302


@pytest.mark.django_db
@override_settings(TRUSTED_PROXY_HOPS=1, PASSWORD_HASHERS=_FAST_HASHER)
def test_ip_rate_limit_separates_clients_behind_one_proxy(client):
    """Behind the TLS-terminating proxy docs/deploy.md requires, every
    request arrives with the proxy's REMOTE_ADDR. Keying the limit on
    that gives an entire competition one shared 20/h allowance, so the
    first twenty logins lock out everyone else at the venue."""
    _exhaust_ip_bucket(client, "203.0.113.1", "a")

    exhausted = client.post(
        LOGIN_URL, {"email": "a20@example.test"}, HTTP_X_FORWARDED_FOR="203.0.113.1"
    )
    assert exhausted.status_code == 429

    # A different real client behind the same proxy must still get in.
    other = client.post(LOGIN_URL, {"email": "b0@example.test"}, HTTP_X_FORWARDED_FOR="203.0.113.2")
    assert other.status_code == 302


@pytest.mark.django_db
@override_settings(TRUSTED_PROXY_HOPS=0, PASSWORD_HASHERS=_FAST_HASHER)
def test_spoofed_forwarded_for_cannot_escape_the_ip_bucket(client):
    """With no proxy declared, X-Forwarded-For is caller-controlled. If
    it fed the bucket key, an attacker would mint a fresh allowance per
    request and the limit would be decorative."""
    _exhaust_ip_bucket(client, "198.51.100.1", "c")

    blocked = client.post(
        LOGIN_URL, {"email": "c20@example.test"}, HTTP_X_FORWARDED_FOR="198.51.100.99"
    )
    assert blocked.status_code == 429


@pytest.mark.django_db
def test_rate_limit_per_email_returns_429(client):
    email = "target@example.test"
    for _ in range(5):
        r = client.post(LOGIN_URL, {"email": email})
        assert r.status_code == 302
    blocked = client.post(LOGIN_URL, {"email": email})
    assert blocked.status_code == 429


@pytest.mark.django_db
def test_rate_limit_per_email_is_case_and_whitespace_insensitive(client):
    """The canonical-key bypass: without normalisation an attacker could
    send ``Target@x`` / ``target@x`` / `` target@x `` to bypass the 5/h
    cap while still spamming the same normalised address."""
    variants = [
        "target@example.test",
        "Target@Example.Test",
        " target@example.test ",
        "TARGET@EXAMPLE.TEST",
        "target@example.TEST",
    ]
    for v in variants:
        r = client.post(LOGIN_URL, {"email": v})
        assert r.status_code == 302
    # Sixth variant → all hit the same normalised bucket → 429.
    blocked = client.post(LOGIN_URL, {"email": "TaRgEt@Example.test"})
    assert blocked.status_code == 429


# ---------------------------------------------------------------------------
# Timing parity — existing vs new email must be within a tight bound
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_post_timing_parity_between_existing_and_new_email(client):
    UserFactory(email="existing@example.test")

    def timed(email):
        from django.core.cache import cache

        cache.clear()
        start = time.perf_counter()
        client.post(LOGIN_URL, {"email": email})
        return time.perf_counter() - start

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
    response = client.get(LOGOUT_URL)
    assert response.status_code == 405
