"""Magic-link login bound to the requesting browser.

The login POST stores a random nonce in the session and emails a link
carrying the same nonce; verify accepts the sesame token only when the two
match, so a forwarded link is useless on another device. A validated ``next``
rides along in the same session so verify can return the user to the page
that sent them. The mail also carries a short code (``core.login_code``) for the
same session, typed on the sent page; using either one uses up both. Sesame's
middleware stays disabled because it would authenticate ``?token=`` before this
challenge check runs.
"""

import logging
import re
import secrets
import smtplib
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import translation
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext, gettext_noop
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_query_string, get_user

from core import login_code
from core.i18n.choice import keep_on_account, supported
from core.people.service import link_people
from core.ratelimit import client_ip
from core.web.landing import post_login_url
from core.web.nav import safe_next_url

User = get_user_model()
logger = logging.getLogger(__name__)

SESSION_CHALLENGE_KEY = "login_challenge"
# Where verify sends the user; set only from a ``safe_next_url``-validated value.
SESSION_NEXT_KEY = "login_next"
# A digest of the address last typed, whether or not a mail went out: the bucket for code tries.
SESSION_ADDRESS_KEY = "login_address"
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]+")

# Same text on every POST outcome so responses cannot enumerate registered emails.
_GENERIC_SENT_MESSAGE = gettext_noop("If that email is registered, a sign-in link has been sent.")

# One text for every reason (wrong, expired, used, no tries left, no mail sent), so it does not
# tell whether a code exists for the address.
_BAD_CODE_MESSAGE = gettext_noop(
    "That code did not work. Check it and try again. A code works once, for 15 minutes and up "
    "to 5 tries, and only in the browser where you requested it."
)
_TOO_MANY_CODES_MESSAGE = gettext_noop("Too many codes tried. Please try again later.")


def _normalise_email(raw):
    return (raw or "").strip().lower()


def _rate_limit_email_key(_group, request):
    """One per-address bucket for every spelling that reaches the same mailbox.

    Casing, surrounding whitespace and a ``+tag`` suffix (``victim+1@x``, ``victim+2@x``)
    all land in ``victim@x``'s bucket. Dots are kept: some providers treat them as part
    of the address.
    """
    local, at, domain = _normalise_email(request.POST.get("email")).rpartition("@")
    if not at:
        return domain
    return f"{local.split('+', 1)[0]}@{domain}"


def _code_address_key(group, request):
    return request.session.get(SESSION_ADDRESS_KEY) or client_ip(group, request)


def _site_mail_key(_group, _request):
    return "site"


def _site_mail_rate(_group, _request):
    return f"{settings.LOGIN_EMAILS_PER_HOUR}/h"


def _new_account_ceiling_reached(request, *, count: bool) -> bool:
    """Site-wide hourly ceiling on accounts created by login requests.

    Only a login request that creates its account counts (``count=True``): that is the
    spam risk. Existing accounts are limited per address and per client only. With
    ``count=False`` it only reports whether the ceiling is already spent.
    """
    return is_ratelimited(
        request,
        group="login-mail-site",
        key=_site_mail_key,
        rate=_site_mail_rate,
        increment=count,
    )


def _valid_email(email) -> bool:
    try:
        validate_email(email)
    except ValidationError:
        return False
    return True


def _find_user(email):
    return User.objects.filter(email__iexact=email).first()


def _create_user(email):
    """Create a passwordless user, or return the one a concurrent POST just created."""
    try:
        with transaction.atomic():
            return User.objects.create_user(email=email)
    except IntegrityError:
        return _find_user(email)


def _get_or_create_user(email):
    """Look up (case-insensitively) or create a passwordless user; ``None`` if invalid.

    For staff-driven adds, which never count against the new-account ceiling.
    """
    if not _valid_email(email):
        return None
    return _find_user(email) or _create_user(email)


def _send_login_link(request, user, email) -> bool:
    challenge = secrets.token_urlsafe(32)
    verify_url = request.build_absolute_uri(
        reverse("accounts:verify") + get_query_string(user) + f"&challenge={challenge}"
    )
    code = login_code.new_code()
    # An account without a language: the one chosen in this browser.
    with translation.override(supported(user.language) or translation.get_language()):
        subject = gettext("Your RCJ Scoreboard sign-in link")
        text = gettext(
            "Click the link below to sign in. The link works only in the browser where you "
            "requested it, and expires in 1 hour."
        )
        code_text = gettext(
            "Or type this code on the page where you requested the link. It expires in 15 minutes."
        )
    try:
        send_mail(
            subject=subject,
            message=f"{text}\n\n{verify_url}\n\n{code_text}\n\n{code}\n",
            from_email=None,
            recipient_list=[email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # A 500 would reveal which requests failed to send; keep the generic reply.
        logger.warning("send_mail failed for login link: %s", exc)
        return False
    request.session[SESSION_CHALLENGE_KEY] = challenge
    login_code.remember(request.session, challenge, user, code)
    return True


@require_http_methods(["GET", "POST"])
@ratelimit(key=client_ip, rate="20/h", method="POST", block=False)
@ratelimit(key=_rate_limit_email_key, rate="5/h", method="POST", block=False)
def login_view(request):
    if request.method == "GET":
        next_url = safe_next_url(request)
        # Someone who scanned a referee join QR code should know why they are here.
        # Only the path is checked, so the page says nothing about whether the code works.
        joining = bool(next_url) and urlsplit(next_url).path.startswith(reverse("core:join"))
        return render(
            request, "accounts/login.html", {"next_url": next_url, "joining_as_referee": joining}
        )
    if getattr(request, "limited", False):
        return HttpResponse(
            gettext("Too many sign-in requests. Please try again later."),
            status=429,
            content_type="text/plain",
        )
    email = _normalise_email(request.POST.get("email"))
    # Stored on every path, so the session cookie does not tell which addresses got a mail.
    request.session[SESSION_ADDRESS_KEY] = salted_hmac(
        "core.login_address", _rate_limit_email_key(None, request), algorithm="sha256"
    ).hexdigest()
    # Timing parity: a PBKDF2 hash on every path swamps the lookup-vs-insert delta.
    make_password("dummy-for-timing-parity")
    user = None
    if _valid_email(email):
        user = _find_user(email)
        if user is None:
            if _new_account_ceiling_reached(request, count=True):
                # No account, no mail. The sent page tells every visitor about the
                # ceiling, so the reply does not reveal whether an account exists.
                logger.warning("login account not created: new-account hourly ceiling reached")
            else:
                user = _create_user(email)
        # A deactivated account gets no mail, the same as an unknown address.
        if user is not None and user.is_active and _send_login_link(request, user, email):
            _remember_next(request)
    return HttpResponseRedirect(reverse("accounts:login_sent"))


def _remember_next(request):
    next_url = safe_next_url(request)
    if next_url:
        request.session[SESSION_NEXT_KEY] = next_url
    else:
        # A stale value from an earlier request must not hijack this login.
        request.session.pop(SESSION_NEXT_KEY, None)


@sensitive_post_parameters("code")
@require_http_methods(["GET", "HEAD", "POST"])
@ratelimit(key=client_ip, rate="60/h", method="POST", block=False)
@ratelimit(key=_code_address_key, rate="25/h", method="POST", block=False)
def login_sent(request):
    """The page after asking for a link, with the form for the code from the same mail."""
    error, status = "", 200
    if request.method == "POST":
        if getattr(request, "limited", False):
            error, status = _TOO_MANY_CODES_MESSAGE, 429
        else:
            challenge = request.session.get(SESSION_CHALLENGE_KEY)
            user = login_code.redeem(request.session, challenge, request.POST.get("code", ""))
            if user is not None:
                return _sign_in(request, user)
            error = _BAD_CODE_MESSAGE
    # Shown to every visitor while the ceiling is spent, whether or not they have an
    # account, so it says nothing about any one address.
    busy = _new_account_ceiling_reached(request, count=False)
    return render(
        request,
        "accounts/login_sent.html",
        {
            "message": gettext(_GENERIC_SENT_MESSAGE),
            "new_accounts_busy": busy,
            "code_error": error and gettext(error),
        },
        status=status,
    )


def _sign_in(request, user):
    """Sign ``user`` in and go to the page that sent them: the end of the link and the code."""
    request.session.pop(SESSION_CHALLENGE_KEY, None)
    request.session.pop(login_code.SESSION_CODE_KEY, None)
    request.session.pop(SESSION_ADDRESS_KEY, None)
    # Popped before login(), which flushes the session when switching users.
    next_url = request.session.pop(SESSION_NEXT_KEY, None)
    login(request, user, backend="sesame.backends.ModelBackend")
    link_people(user)
    keep_on_account(request, user)
    return HttpResponseRedirect(next_url or post_login_url(user))


@require_http_methods(["GET"])
def verify_view(request):
    session_challenge = request.session.get(SESSION_CHALLENGE_KEY)
    url_challenge = request.GET.get("challenge", "")
    # token_urlsafe's alphabet only; compare_digest raises on non-ASCII text.
    if (
        not session_challenge
        or not _CHALLENGE_RE.fullmatch(url_challenge)
        or not secrets.compare_digest(session_challenge, url_challenge)
    ):
        # The pending challenge stays: a wrong one cannot be guessed into a match
        # (256 bits), and burning it would let any link the browser is sent to
        # (a cross-site navigation carries the session cookie) kill a genuine login.
        return render(request, "accounts/login_invalid.html", status=400)
    # Popped on a match, so the challenge is still single-use.
    del request.session[SESSION_CHALLENGE_KEY]
    user = get_user(request) if login_code.claim_sign_in(session_challenge) else None
    if user is None:
        return render(request, "accounts/login_invalid.html", status=400)
    return _sign_in(request, user)


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
