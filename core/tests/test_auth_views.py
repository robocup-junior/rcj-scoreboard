import re
import smtplib
import time
import types

import django_ratelimit.core
import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError
from django.test import Client, override_settings
from django.urls import get_resolver, reverse

from core.tests.auth_views_helpers import LOGIN_URL, SENT_URL, mailed_code, mailed_link
from core.tests.factories import UserFactory
from core.views import auth
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

User = get_user_model()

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
    """A user who has just asked for the e-mail in ``client``."""
    user = UserFactory()
    _post(client, user.email)
    return user


def _type_code(client, code):
    return client.post(SENT_URL, {"code": code})


def _signed_in(client):
    return "_auth_user_id" in client.session


def _is_signed_in_as(client, user):
    return client.session.get("_auth_user_id") == str(user.pk)


def _pass_time(monkeypatch, seconds):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + seconds)


def _assert_generic(response):
    assert response.status_code == 302
    assert response["Location"] == SENT_URL


@pytest.mark.sweep
def test_the_mail_goes_to_the_account_whatever_the_case(client):
    user = UserFactory(email="mixed@example.test")
    _assert_generic(_post(client, "MIXED@Example.Test"))
    [message] = mail.outbox
    assert message.to == [user.email]
    client.get(mailed_link())
    assert _is_signed_in_as(client, user)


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
def test_an_invalid_address_is_shown_again_and_gets_no_mail(client, email):
    response = client.post(LOGIN_URL, {"email": email, "next": "/app/"})
    page = response.content.decode()
    assert 'id="email_error"' in page and 'name="next" value="/app/"' in page
    assert mail.outbox == [] and not User.objects.exists()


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


def test_a_failing_mail_server_looks_the_same_and_the_log_has_no_address(
    client, monkeypatch, caplog
):
    def refuse(*_args, **_kwargs):
        raise smtplib.SMTPRecipientsRefused({"smtp-down@example.test": (550, b"no such user")})

    monkeypatch.setattr("django.core.mail.EmailMessage.send", refuse)
    _assert_generic(_post(client, "smtp-down@example.test"))
    assert "SMTPRecipientsRefused" in caplog.text and "smtp-down" not in caplog.text


@pytest.mark.sweep
def test_the_link_signs_in_once_and_rotates_the_session(client, requested):
    link, pre_key = mailed_link(), client.session.session_key
    response = client.get(link)
    assert (response.status_code, response["Location"]) == (302, settings.LOGIN_REDIRECT_URL)
    assert _is_signed_in_as(client, requested)
    assert client.session.session_key != pre_key
    assert not Session.objects.filter(session_key=pre_key).exists()
    assert client.get(link).status_code == 400


@pytest.mark.sweep
@pytest.mark.parametrize("bad", ["attacker-supplied", "%C3%A9t%C3%A9", "%00", "a%0A", ""])
def test_a_bad_link_is_rejected_and_keeps_the_real_one(client, requested, bad):
    """Never a 500, and it does not burn the link the browser is still waiting for."""
    assert client.get(f"{reverse('accounts:verify')}?token={bad}").status_code == 400
    assert not _signed_in(client)
    client.get(mailed_link())
    assert _is_signed_in_as(client, requested)


def test_a_link_opened_elsewhere_signs_nobody_in_and_says_to_type_the_code(client, requested):
    """Also in a browser that waits for an e-mail of its own, and the link is not used up."""
    link = mailed_link()
    stranger, waiting = Client(), Client()
    _post(waiting, "someone.else@example.test")
    for browser in (stranger, waiting):
        response = browser.get(link)
        assert response.status_code == 400 and not _signed_in(browser)
        assert b"type the code from the same e-mail" in response.content
    client.get(link)
    assert _is_signed_in_as(client, requested)


@pytest.mark.sweep
def test_deactivated_user_gets_the_generic_reply_and_no_mail(client):
    user = UserFactory(email="gone@example.test", is_active=False)
    _assert_generic(_post(client, "gone@example.test"))
    assert mail.outbox == []
    assert User.objects.filter(email__iexact=user.email).count() == 1


@pytest.mark.sweep
def test_login_form_carries_a_safe_next(client):
    assert b'name="next" value="/t/x/"' in client.get(f"{LOGIN_URL}?next=/t/x/").content
    page = client.get(f"{LOGIN_URL}?next=https://evil.test/").content
    assert page.count(b'name="next"') == 1  # the language menu's: back to this page
    assert b'value="https://evil.test/"' not in page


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
    for use in (
        lambda: client.get(mailed_link()),
        lambda: client.post(SENT_URL, {"code": mailed_code(), "next": next_url}),
    ):
        client.post(LOGIN_URL, {"email": user.email, "next": next_url})
        assert use()["Location"] == settings.LOGIN_REDIRECT_URL


@pytest.mark.sweep
def test_later_request_without_next_clears_a_stale_one(client):
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email, "next": "/t/old/"})
    _post(client, user.email)
    assert client.get(mailed_link())["Location"] == settings.LOGIN_REDIRECT_URL


def _page(response, email):
    """The page without the typed address and without its CSRF tokens and nonces, which differ on
    every request."""
    return re.sub(
        rb'(name="csrf(?:middlewaretoken" value|-token" content)|nonce)="[^"]*"',
        b"",
        response.content.replace(email.encode(), b""),
    )


@pytest.mark.parametrize(
    "use",
    [
        lambda client: client.get(mailed_link()),
        lambda client: _type_code(client, mailed_code()),
        lambda client: _type_code(client, f" {mailed_code().replace('-', ' ')} ".lower()),
    ],
    ids=["link", "code", "code typed loosely"],
)
def test_link_and_code_sign_in_and_go_to_next(client, use):
    user = UserFactory()
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "de"
    client.post(LOGIN_URL, {"email": user.email, "next": "/join/ABCD2345/"})
    client.get(reverse("core:home"))  # looks around while the mail is on its way
    assert use(client)["Location"] == "/join/ABCD2345/"
    assert _is_signed_in_as(client, user)
    assert not {auth.SESSION_KEY, "account_login"} & set(client.session.keys())
    user.refresh_from_db()
    assert user.language == "de"  # kept on the account


def _put_back(client, before):
    """What a parallel or replayed request would write back."""
    session = client.session
    session.clear()
    session.update(before)
    session.save()


def test_five_wrong_codes_void_the_code_even_when_sent_at_once(client, requested):
    """allauth counts in the session, where each of several requests at once starts from the same
    count, so the session is put back after every try."""
    before = dict(client.session)
    _type_code(client, "no code")  # cannot be a code, so it costs no try
    for _ in range(settings.ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS):
        assert b"That code did not work" in _type_code(client, "BBBBBBBB").content
        _put_back(client, before)
    assert b"That code did not work" in _type_code(client, mailed_code()).content
    assert not _signed_in(client)
    client.get(mailed_link())  # the link still works
    assert _is_signed_in_as(client, requested)


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_the_601st_typed_code_is_refused_and_the_answer_does_not_depend_on_it(client, requested):
    """Or it would tell a right code from a wrong one, at no cost. Slow (some seconds): it takes
    600 requests to reach the limit."""
    right = mailed_code()
    somebody = Client()  # behind the same address
    _post(somebody, "someone.else@example.test")
    for _ in range(600):
        assert _type_code(somebody, "no code").status_code == 200
    answers = [_type_code(client, code) for code in (right, "BBBBBBBB")]
    assert [a.status_code for a in answers] == [429, 429]
    assert _page(answers[0], requested.email) == _page(answers[1], requested.email)
    assert b"Too many codes tried" in answers[0].content and not _signed_in(client)


def test_the_last_try_may_still_be_right_and_the_next_one_asks_for_a_new_mail(client, requested):
    for _ in range(settings.ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS - 1):
        _type_code(client, "BBBBBBBB")
    before = dict(client.session)
    _type_code(client, mailed_code())
    assert _signed_in(client)

    other = Client()
    _put_back(other, before)
    other.cookies[settings.SESSION_COOKIE_NAME] = other.session.session_key
    response = other.post(SENT_URL, {"code": "BBBBBBBB", "next": "/app/"}, follow=True)
    assert response.redirect_chain == [(f"{LOGIN_URL}?next=%2Fapp%2F", 302)]
    assert b"That code no longer works" in response.content


def test_the_code_expires_before_the_link(client, requested, monkeypatch):
    _pass_time(monkeypatch, 15 * 60 + 1)
    assert _type_code(client, mailed_code())["Location"] == LOGIN_URL
    assert not _signed_in(client)
    client.get(mailed_link())
    assert _is_signed_in_as(client, requested)


@pytest.mark.sweep
def test_the_link_expires(client, requested, monkeypatch):
    _pass_time(monkeypatch, 60 * 60 + 1)
    assert client.get(mailed_link()).status_code == 400
    assert not _signed_in(client)


def test_code_works_only_in_the_session_that_asked_for_it(requested):
    code = mailed_code()
    stranger, other = Client(), Client()
    _post(other, "someone.else@example.test")  # with a code of its own
    for client in (stranger, other):
        _type_code(client, code)
        assert not _signed_in(client)


@pytest.mark.parametrize("change", ["deactivated", "address changed", "signed in elsewhere"])
def test_link_and_code_die_with_the_account_they_were_sent_to(client, requested, change):
    """And the code page answers as for any wrong code."""
    if change == "signed in elsewhere":
        Client().force_login(requested)
    else:
        requested.is_active = change != "deactivated"
        requested.email = "new@example.test" if change == "address changed" else requested.email
        requested.save()
    assert b"That code did not work" in _type_code(client, mailed_code()).content
    assert client.get(mailed_link()).status_code == 400
    assert not _signed_in(client)


@pytest.mark.parametrize("first", ["code", "link"])
@pytest.mark.parametrize("second", ["code", "link"])
def test_link_and_code_together_sign_in_once(client, requested, first, second):
    """Also for a second request that still has the session as it was before the first."""
    before = dict(client.session)
    use = {
        "code": lambda c: _type_code(c, mailed_code()),
        "link": lambda c: c.get(mailed_link()),
    }
    last_login = requested.last_login
    use[first](client)
    assert _signed_in(client)
    with unlogged_writes("test data: both requests read the account before either signed in"):
        User.objects.filter(pk=requested.pk).update(last_login=last_login)
    replay = Client()
    _put_back(replay, before)
    replay.cookies[settings.SESSION_COOKIE_NAME] = replay.session.session_key
    use[second](replay)
    assert not _signed_in(replay)


@pytest.mark.parametrize("use", ["code", "link"])
def test_a_signed_in_person_changes_account_only_when_the_mail_is_used(client, use):
    first, second = UserFactory(), UserFactory()
    client.force_login(first)
    _assert_generic(_post(client, second.email))
    assert client.get(SENT_URL).status_code == 200
    _type_code(client, "BBBBBBBB")
    assert _is_signed_in_as(client, first)
    _type_code(client, mailed_code()) if use == "code" else client.get(mailed_link())
    assert _is_signed_in_as(client, second)


@pytest.mark.sweep
@override_settings(ALLOWED_HOSTS=["testserver", "other.test"])
def test_a_signed_in_visitor_of_the_code_page_is_sent_to_this_site_only(client):
    client.force_login(UserFactory())
    for asked, sent in (("/profile/", "/profile/"), ("http://other.test/", "/")):
        assert client.get(SENT_URL, {"next": asked})["Location"] == sent


@pytest.mark.parametrize("why", ["no tries left", "too old"])
def test_a_signed_in_person_is_one_again_once_the_code_is_given_up(client, monkeypatch, why):
    """And the link of that e-mail still works for its hour."""
    first, second = UserFactory(), UserFactory()
    client.force_login(first)
    _post(client, second.email)
    if why == "too old":
        _pass_time(monkeypatch, 15 * 60 + 1)
    for _ in range(settings.ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS):
        given_up = _type_code(client, "BBBBBBBB")
        if given_up.status_code == 302:
            break
    assert given_up["Location"] == LOGIN_URL
    assert client.get(SENT_URL, {"next": "/profile/"})["Location"] == "/profile/"
    assert _is_signed_in_as(client, first)
    client.get(mailed_link())
    assert _is_signed_in_as(client, second)


def test_signing_in_on_the_way_to_the_sign_in_page_says_nothing_about_an_old_code(client):
    client.post(LOGIN_URL, {"email": UserFactory().email, "next": LOGIN_URL})
    response = client.post(SENT_URL, {"code": mailed_code(), "next": LOGIN_URL}, follow=True)
    assert response.redirect_chain == [(LOGIN_URL, 302)] and _signed_in(client)
    assert b"no longer works" not in response.content


def test_people_signed_in_by_an_earlier_link_stay_signed_in(client):
    client.force_login(UserFactory(), backend="sesame.backends.ModelBackend")
    assert client.get(reverse("core:profile")).status_code == 200


@pytest.mark.parametrize("use", ["code", "link"])
@pytest.mark.parametrize("verified", [True, False])
def test_only_the_address_of_the_account_opens_it(client, use, verified):
    """allauth keeps addresses in a table of its own. An address left there from before a change,
    or put there without being confirmed, opens nothing and stops nobody."""
    owner = UserFactory(email="new@example.test")
    row = {"user": owner, "verified": verified, "primary": True}
    with unlogged_writes("test data: a row the scoreboard never writes"):
        EmailAddress.objects.create(email="old@example.test", **row)
    _post(client, "old@example.test")
    assert mail.outbox[-1].to == ["old@example.test"]
    _type_code(client, mailed_code()) if use == "code" else client.get(mailed_link())
    newcomer = User.objects.get(email="old@example.test")
    assert newcomer != owner and _is_signed_in_as(client, newcomer)
    owner.refresh_from_db()
    assert owner.email == "new@example.test"


def test_nothing_fills_or_edits_the_librarys_list_of_addresses(client, requested):
    _type_code(client, mailed_code())
    assert _signed_in(client) and not EmailAddress.objects.exists()
    assert EmailAddress not in admin.site._registry
    names = {name for name in get_resolver().reverse_dict if isinstance(name, str)}
    assert {name for name in names if name.startswith("account_")} == {
        "account_login",
        "account_request_login_code",
        "account_confirm_login_code",
    }


def test_an_address_without_a_mail_looks_the_same_on_the_code_page():
    UserFactory(email="known@example.test")
    UserFactory(email="gone@example.test", is_active=False)
    seen = []
    for email in ("known@example.test", "gone@example.test"):
        client = Client()
        sent = _post(client, email)
        typed = ["", "-", "\u00c4" * 8, *["BBBBBBBB"] * 7]
        pages = [client.get(SENT_URL), *(_type_code(client, code) for code in typed)]
        seen.append(
            (
                sent["Location"],
                sorted(sent.cookies),
                [(p.status_code, _page(p, email)) for p in pages],
            )
        )
    assert len(mail.outbox) == 1
    assert seen[0] == seen[1]


@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_wrong_codes_of_a_stranger_do_not_block_the_owner():
    user = UserFactory()
    for _ in range(4):
        stranger = Client()
        _post(stranger, user.email)
        for _ in range(10):
            _type_code(stranger, "BBBBBBBB")
    owner = Client()
    _post(owner, user.email)
    _type_code(owner, mailed_code())
    assert _signed_in(owner)


def test_asking_again_keeps_where_the_person_was_going(client):
    sent = client.post(LOGIN_URL, {"email": "known@example.test", "next": "/app/"})
    assert sent["Location"] == f"{SENT_URL}?next=%2Fapp%2F"
    pages = client.get(sent["Location"]), client.post(SENT_URL, {"code": "2", "next": "/app/"})
    for page in pages:
        assert f'href="{LOGIN_URL}?next=%2Fapp%2F"' in page.content.decode()
    outside = client.post(LOGIN_URL, {"email": "known@example.test", "next": "https://evil.test/"})
    assert outside["Location"] == SENT_URL


def _post_via_proxy(client, email, forwarded_for):
    return client.post(LOGIN_URL, {"email": email}, HTTP_X_FORWARDED_FOR=forwarded_for)


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(TRUSTED_PROXY_HOPS=1)
@pytest.mark.parametrize(
    "one, same, other",
    [
        ("203.0.113.1", "203.0.113.1", "203.0.113.2"),
        # IPv6: a network (/64) counts as one, as a single phone can use all its addresses.
        ("2001:db8:0:1::a", "2001:db8:0:1:ffff::b", "2001:db8:0:2::a"),
    ],
    ids=["IPv4", "IPv6"],
)
def test_a_hall_behind_one_address_gets_200_mails_an_hour(client, one, same, other):
    """Slow (about 1 s): it takes 200 requests to reach the limit."""
    for i in range(200):
        assert _post_via_proxy(client, f"a{i}@example.test", one).status_code == 302
    limited = _post_via_proxy(client, "a200@example.test", same)
    assert limited.status_code == 429 and len(mail.outbox) == 200
    assert b"Too many sign-in requests" in limited.content and b"a200@" in limited.content
    assert _post_via_proxy(client, "b0@example.test", other).status_code == 302


@pytest.mark.sweep
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@override_settings(TRUSTED_PROXY_HOPS=0)
def test_spoofed_forwarded_for_cannot_escape_the_ip_bucket(client):
    """Slow (about 1 s), as above."""
    for i in range(200):
        assert _post_via_proxy(client, f"c{i}@example.test", "198.51.100.1").status_code == 302
    assert _post_via_proxy(client, "c200@example.test", "198.51.100.99").status_code == 429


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
    client.get(mailed_link())
    assert _is_signed_in_as(client, user)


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
        pages.append(_page(client.get(SENT_URL), email))
    assert pages[0] == pages[1]
    assert b"Too many sign-in requests right now" in pages[0]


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
