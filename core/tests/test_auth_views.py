import re
import smtplib
import time
import types

import django_ratelimit.core
import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError
from django.test import Client, override_settings
from django.urls import reverse

from core import login_code
from core.tests.auth_views_helpers import LOGIN_URL, _challenge, _verify
from core.tests.factories import UserFactory
from core.views.auth import SESSION_NEXT_KEY
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

User = get_user_model()

SENT_URL = "/accounts/login/sent/"
LOGOUT_URL = "/accounts/logout/"


@pytest.fixture(autouse=True)
def _clear_ratelimit_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def _freeze_ratelimit_window(monkeypatch):
    """django-ratelimit keys counters by an epoch-aligned window, so a test that straddles
    a window boundary splits its POSTs across two counters and never reaches the limit.
    Freeze only the clock the library reads."""
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))


def _post(client, email):
    return client.post(LOGIN_URL, {"email": email})


@pytest.fixture
def requested(client):
    """A user who has just requested a link in ``client``: (user, challenge)."""
    user = UserFactory()
    _post(client, user.email)
    return user, _challenge(client)


def _assert_generic(response):
    assert response.status_code == 302
    assert response["Location"] == SENT_URL


@pytest.mark.sweep
def test_login_form_and_sent_page_render(client):
    form = client.get(LOGIN_URL).content
    assert b'name="email"' in form
    assert b"csrfmiddlewaretoken" in form
    assert b"a sign-in link has been sent" in client.get(SENT_URL).content


@pytest.mark.sweep
def test_post_mails_a_link_carrying_the_session_challenge(client):
    user = UserFactory(email="mixed@example.test")
    _assert_generic(_post(client, "MIXED@Example.Test"))
    [message] = mail.outbox
    assert message.to == [user.email]
    assert "login/verify" in message.body
    assert f"challenge={_challenge(client)}" in message.body


@pytest.mark.sweep
def test_post_finds_user_stored_with_unnormalised_casing(client):
    # update() bypasses the lowercasing in save().
    with unlogged_writes("test data: an address stored before save() lowercased it"):
        User.objects.filter(pk=UserFactory().pk).update(email="MixedCase@Example.Test")
    _assert_generic(_post(client, "mixedcase@example.test"))
    assert len(mail.outbox) == 1
    assert User.objects.filter(email__iexact="mixedcase@example.test").count() == 1


@pytest.mark.sweep
def test_new_email_creates_passwordless_user_with_same_response(client):
    UserFactory(email="exists@example.test")
    existing = _post(client, "exists@example.test")
    new = _post(client, "brand-new@example.test")
    assert existing["Location"] == new["Location"] == SENT_URL
    assert len(mail.outbox) == 2
    assert not User.objects.get(email="brand-new@example.test").has_usable_password()


@pytest.mark.parametrize("email", ["", "victim@example.test\r\nBcc: attacker@evil"])
def test_invalid_email_gets_generic_response_without_mail(client, email):
    _assert_generic(_post(client, email))
    assert mail.outbox == []
    assert _challenge(client) is None


def test_concurrent_create_race_returns_generic_302(client, monkeypatch):
    email = "race@example.test"
    User.objects.create_user(email=email)  # the winning concurrent POST
    calls = {"create": 0, "missed": False}

    def exploding_create_user(**kwargs):
        calls["create"] += 1
        raise IntegrityError("simulated race on core_user_email_ci_uniq")

    original_filter = User.objects.filter

    def racy_filter(*args, **kwargs):
        if not calls["missed"] and kwargs == {"email__iexact": email}:
            calls["missed"] = True
            return User.objects.none()
        return original_filter(*args, **kwargs)

    monkeypatch.setattr(User.objects, "create_user", exploding_create_user)
    monkeypatch.setattr(User.objects, "filter", racy_filter)
    _assert_generic(_post(client, email))
    assert User.objects.filter(email__iexact=email).count() == 1
    assert calls == {"create": 1, "missed": True}


def test_smtp_failure_returns_generic_302_without_challenge(client, monkeypatch):
    def dead_send_mail(*_args, **_kwargs):
        raise smtplib.SMTPConnectError(421, b"simulated outage")

    monkeypatch.setattr("core.views.auth.send_mail", dead_send_mail)
    _assert_generic(_post(client, "smtp-down@example.test"))
    assert _challenge(client) is None


@pytest.mark.sweep
def test_verify_logs_in_once_and_rotates_session(client, requested):
    user, challenge = requested
    pre_key = client.session.session_key
    response = _verify(client, user, challenge)
    assert response.status_code == 302
    assert response["Location"] == settings.LOGIN_REDIRECT_URL
    assert int(client.session["_auth_user_id"]) == user.pk
    assert _challenge(client) is None
    assert client.session.session_key != pre_key
    assert not Session.objects.filter(session_key=pre_key).exists()
    assert _verify(client, user, challenge).status_code == 400


@pytest.mark.sweep
@pytest.mark.parametrize(
    "bad",
    [
        "attacker-supplied",
        "%C3%A9t%C3%A9",
        "%00",
        pytest.param("a%0A", marks=pytest.mark.sweep),
        pytest.param("", marks=pytest.mark.sweep),
    ],
)
def test_verify_bad_challenge_is_rejected_and_keeps_the_real_one(client, requested, bad):
    """A bad challenge (wrong, non-ASCII, control characters, empty) is a 400, never a
    500, and does not burn the genuine link the browser is still waiting on."""
    user, challenge = requested
    assert _verify(client, user, bad).status_code == 400
    assert "_auth_user_id" not in client.session
    assert _challenge(client) == challenge
    assert _verify(client, user, challenge).status_code == 302
    assert int(client.session["_auth_user_id"]) == user.pk


def test_verify_from_another_browser_is_rejected(requested):
    user, challenge = requested
    attacker = Client()
    assert _verify(attacker, user, challenge).status_code == 400
    assert "_auth_user_id" not in attacker.session


@pytest.mark.sweep
def test_deactivated_user_gets_the_generic_reply_and_no_mail(client):
    user = UserFactory(email="gone@example.test", is_active=False)
    _assert_generic(_post(client, "gone@example.test"))
    assert mail.outbox == []
    assert _challenge(client) is None
    assert User.objects.filter(email__iexact=user.email).count() == 1


def test_link_sent_before_deactivation_no_longer_signs_in(client, requested):
    user, challenge = requested
    user.is_active = False
    user.save(update_fields=["is_active"])
    assert _verify(client, user, challenge).status_code == 400
    assert "_auth_user_id" not in client.session


@pytest.mark.sweep
def test_login_form_carries_a_safe_next(client):
    assert b'name="next" value="/t/x/"' in client.get(f"{LOGIN_URL}?next=/t/x/").content
    page = client.get(f"{LOGIN_URL}?next=https://evil.test/").content
    assert page.count(b'name="next"') == 1  # the language menu's: back to this page
    assert b'value="https://evil.test/"' not in page


def test_verify_returns_to_next_once(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email, "next": "/join/ABCD2345/"})
    response = _verify(client, user, _challenge(client))
    assert response["Location"] == "/join/ABCD2345/"
    assert SESSION_NEXT_KEY not in client.session


@pytest.mark.parametrize(
    "next_url",
    [
        "https://evil.test/",
        pytest.param("//evil.test/", marks=pytest.mark.sweep),
        "javascript:alert(1)",
    ],
)
def test_offsite_next_is_ignored(client, next_url):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email, "next": next_url})
    assert SESSION_NEXT_KEY not in client.session
    assert _verify(client, user, _challenge(client))["Location"] == settings.LOGIN_REDIRECT_URL


@pytest.mark.sweep
def test_later_request_without_next_clears_a_stale_one(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email, "next": "/t/old/"})
    _post(client, user.email)
    assert _verify(client, user, _challenge(client))["Location"] == settings.LOGIN_REDIRECT_URL


@pytest.mark.sweep
def test_next_is_not_stored_when_no_link_was_sent(client):
    client.post(LOGIN_URL, {"email": "not-an-email", "next": "/t/x/"})
    assert SESSION_NEXT_KEY not in client.session


def _mailed_code():
    """The code, on a line of its own in the last mail."""
    return re.search(r"^[A-Z2-9]{8}$", mail.outbox[-1].body, re.MULTILINE).group()


def _type_code(client, code):
    return client.post(SENT_URL, {"code": code})


def _signed_in(client):
    return "_auth_user_id" in client.session


def _page(response):
    """The page without its CSRF tokens and nonces, which differ on every request."""
    return re.sub(
        rb'(name="csrf(?:middlewaretoken" value|-token" content)|nonce)="[^"]*"',
        b"",
        response.content,
    )


@pytest.mark.parametrize(
    "spell", [str, lambda code: f" {code[:4]}-{code[4:]} ".lower()], ids=["as mailed", "loose"]
)
def test_code_signs_in_and_goes_to_next(client, spell):
    user = UserFactory()
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "de"
    client.post(LOGIN_URL, {"email": user.email, "next": "/join/ABCD2345/"})
    code = _mailed_code()
    assert code not in str(dict(client.session))
    response = _type_code(client, spell(code))
    assert response["Location"] == "/join/ABCD2345/"
    assert int(client.session["_auth_user_id"]) == user.pk
    assert not {"login_challenge", "login_code", "login_next"} & set(client.session.keys())
    user.refresh_from_db()
    assert user.language == "de"  # kept on the account, as with the link


def test_five_wrong_codes_void_the_code_even_with_the_old_session_put_back(client, requested):
    user, challenge = requested
    code = _mailed_code()
    before = dict(client.session)
    wrong = "2" * 8 if code != "2" * 8 else "3" * 8
    _type_code(client, "no code")  # cannot be a code, so it costs no try
    for _ in range(login_code.MAX_TRIES):
        assert b"That code did not work" in _type_code(client, wrong).content
    session = client.session
    session.update(before)  # what a parallel or replayed request would write back
    session.save()
    _type_code(client, code)
    assert not _signed_in(client)
    assert _verify(client, user, challenge).status_code == 302  # the link still works


def test_the_last_try_may_still_be_right(client, requested):
    for _ in range(login_code.MAX_TRIES - 1):
        _type_code(client, "22222222")
    _type_code(client, _mailed_code())
    assert _signed_in(client)


def test_code_expires(client, requested, monkeypatch):
    later = time.time() + login_code.VALID_SECONDS + 1
    monkeypatch.setattr(login_code, "time", types.SimpleNamespace(time=lambda: later))
    _type_code(client, _mailed_code())
    assert not _signed_in(client)


def test_code_works_only_in_the_session_that_asked_for_it(requested):
    code = _mailed_code()
    stranger, other = Client(), Client()
    _post(other, "someone.else@example.test")  # with a code of its own
    for client in (stranger, other):
        _type_code(client, code)
        assert not _signed_in(client)


def test_code_dies_with_the_account_or_another_sign_in(client, requested):
    user, _ = requested
    code = _mailed_code()
    user.is_active = False
    user.save(update_fields=["is_active"])
    _type_code(client, code)
    assert not _signed_in(client)
    user.is_active = True
    user.save(update_fields=["is_active"])
    Client().force_login(user)  # moves last_login, which voids the link too
    _type_code(client, code)
    assert not _signed_in(client)


@pytest.mark.parametrize("first", ["code", "link"])
@pytest.mark.parametrize("second", ["code", "link"])
def test_link_and_code_together_sign_in_once(client, requested, first, second):
    """Also for a second request that still has the session as it was before the first."""
    user, challenge = requested
    code = _mailed_code()
    before = dict(client.session)
    use = {
        "code": lambda c: _type_code(c, code),
        "link": lambda c: _verify(c, user, challenge),
    }
    last_login = user.last_login
    use[first](client)
    assert _signed_in(client)
    with unlogged_writes("test data: both requests read the account before either signed in"):
        User.objects.filter(pk=user.pk).update(last_login=last_login)
    replay = Client()
    session = replay.session
    session.update(before)
    session.save()
    replay.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
    use[second](replay)
    assert not _signed_in(replay)


def test_an_address_without_a_mail_looks_the_same_on_the_code_page():
    UserFactory(email="known@example.test")
    UserFactory(email="gone@example.test", is_active=False)
    seen = []
    for email in ("known@example.test", "gone@example.test", "not-an-address"):
        client = Client()
        sent = _post(client, email)
        pages = [client.get(SENT_URL), *(_type_code(client, "22222222") for _ in range(7))]
        seen.append(
            (sent["Location"], sorted(sent.cookies), [(p.status_code, _page(p)) for p in pages])
        )
    assert len(mail.outbox) == 1
    assert seen[0] == seen[1] == seen[2]


@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_wrong_codes_of_a_stranger_do_not_block_the_owner():
    user = UserFactory()
    for _ in range(4):
        stranger = Client()
        _post(stranger, user.email)
        for _ in range(10):
            _type_code(stranger, "22222222")
    owner = Client()
    _post(owner, user.email)
    _type_code(owner, _mailed_code())
    assert _signed_in(owner)


@pytest.mark.parametrize("email", ["known@example.test", "not-an-address"])
def test_asking_again_keeps_where_the_person_was_going(client, email):
    UserFactory(email="known@example.test")
    sent = client.post(LOGIN_URL, {"email": email, "next": "/app/"})
    assert sent["Location"] == f"{SENT_URL}?next=%2Fapp%2F"
    pages = client.get(sent["Location"]), client.post(SENT_URL, {"code": "2", "next": "/app/"})
    for page in pages:
        assert f'href="{LOGIN_URL}?next=%2Fapp%2F"' in page.content.decode()
    outside = client.post(LOGIN_URL, {"email": email, "next": "https://evil.example/"})
    assert outside["Location"] == SENT_URL


def _post_via_proxy(client, email, forwarded_for):
    return client.post(LOGIN_URL, {"email": email}, HTTP_X_FORWARDED_FOR=forwarded_for)


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(TRUSTED_PROXY_HOPS=1)
def test_ip_rate_limit_separates_clients_behind_one_proxy(client):
    for i in range(20):
        assert _post_via_proxy(client, f"a{i}@example.test", "203.0.113.1").status_code == 302
    assert _post_via_proxy(client, "a20@example.test", "203.0.113.1").status_code == 429
    assert _post_via_proxy(client, "b0@example.test", "203.0.113.2").status_code == 302


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(TRUSTED_PROXY_HOPS=0)
def test_spoofed_forwarded_for_cannot_escape_the_ip_bucket(client):
    for i in range(20):
        assert _post_via_proxy(client, f"c{i}@example.test", "198.51.100.1").status_code == 302
    assert _post_via_proxy(client, "c20@example.test", "198.51.100.99").status_code == 429


@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_rate_limit_per_normalised_email(client):
    variants = [
        "target@example.test",
        "Target@Example.Test",
        " target@example.test ",
        "TARGET@EXAMPLE.TEST",
        "target@example.TEST",
    ]
    for variant in variants:
        assert _post(client, variant).status_code == 302
    assert _post(client, "TaRgEt@Example.test").status_code == 429


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_rate_limit_per_email_ignores_plus_tags(client):
    for i in range(5):
        assert _post(client, f"victim+{i}@example.test").status_code == 302
    assert _post(client, "Victim+other@Example.test").status_code == 429
    assert _post(client, "victim@example.test").status_code == 429


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_rate_limit_per_email_keeps_dots(client):
    for _ in range(5):
        assert _post(client, "first.last@example.test").status_code == 302
    assert _post(client, "firstlast@example.test").status_code == 302


def _exhaust_new_account_ceiling(n=2):
    for i in range(n):
        _assert_generic(_post(Client(), f"fresh{i}@example.test"))
    assert len(mail.outbox) == n


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(LOGIN_EMAILS_PER_HOUR=2)
def test_new_account_ceiling_creates_no_account_and_sends_nothing(client):
    _exhaust_new_account_ceiling()
    _assert_generic(_post(client, "ceiling-over@example.test"))
    assert len(mail.outbox) == 2
    assert _challenge(client) is None
    assert not User.objects.filter(email="ceiling-over@example.test").exists()


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(LOGIN_EMAILS_PER_HOUR=2)
def test_new_account_ceiling_never_blocks_an_existing_account(client):
    user = UserFactory(email="existing@example.test")
    _exhaust_new_account_ceiling()
    _post(Client(), "over@example.test")  # spends the ceiling
    mail.outbox.clear()
    _assert_generic(_post(client, user.email))
    [message] = mail.outbox
    assert message.to == [user.email]
    assert _verify(client, user, _challenge(client)).status_code == 302


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(LOGIN_EMAILS_PER_HOUR=2)
def test_ceiling_says_honestly_that_it_could_not_send_without_revealing_accounts():
    existing = UserFactory(email="known@example.test")
    _exhaust_new_account_ceiling()
    _post(Client(), "over@example.test")
    # The same page, whether the address has an account or not.
    pages = []
    for email in (existing.email, "stranger@example.test"):
        client = Client()
        response = _post(client, email)
        assert response["Location"] == SENT_URL
        pages.append(client.get(SENT_URL).content)
    for page in pages:
        assert b"Too many sign-in requests right now" in page
        assert b"try again later" in page
        assert b"If that email is registered" in page


@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_sent_page_has_no_ceiling_notice_while_under_the_ceiling(client):
    _post(client, "one@example.test")
    assert b"Too many sign-in requests" not in client.get(SENT_URL).content


@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(LOGIN_EMAILS_PER_HOUR=1)
def test_staff_adding_a_person_still_mails_when_the_ceiling_is_spent(host_client, tournament):
    from core.tests.factories import PersonFactory

    _post(Client(), "a@example.test")
    _post(Client(), "b@example.test")  # spends the ceiling
    mail.outbox.clear()
    volunteer = PersonFactory(tournament=tournament, email="added@example.test")
    response = host_client.post(
        reverse("tournament:people_inline_assign", kwargs={"slug": tournament.slug}),
        {
            "row": [volunteer.pk],
            f"row_roles_{volunteer.pk}": ["rescue.judge"],
            f"shown_{volunteer.pk}": [],
        },
        HTTP_X_REQUESTED_WITH="fetch",
    )
    assert response.status_code == 200
    assert any("added@example.test" in m.to for m in mail.outbox)


def test_logout_is_post_only_and_clears_session(client):
    client.force_login(UserFactory())
    assert client.get(LOGOUT_URL).status_code == 405
    assert client.post(LOGOUT_URL).status_code == 302
    assert "_auth_user_id" not in client.session
