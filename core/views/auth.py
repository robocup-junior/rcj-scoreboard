"""Magic-link login bound to the requesting browser.

The login POST stores a random nonce in the session and emails a link
carrying the same nonce; verify accepts the sesame token only when the two
match, so a forwarded link is useless on another device. A validated ``next``
rides along in the same session so verify can return the user to the page
that sent them. Sesame's middleware stays disabled because it would
authenticate ``?token=`` before this challenge check runs.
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
from django.utils.translation import gettext, gettext_noop
from django.views.decorators.http import require_http_methods
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_query_string, get_user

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
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]+")

# Same text on every POST outcome so responses cannot enumerate registered emails.
_SENT_MESSAGE = gettext_noop(
    "We've sent a sign-in link to your email. Open it in this browser within 1 hour."
)
# The same while the new-account ceiling is spent, when some addresses get no link.
_BUSY_MESSAGE = gettext_noop("If that email is registered, a sign-in link has been sent.")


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


def _send_login_link(request, user) -> bool:
    challenge = secrets.token_urlsafe(32)
    verify_url = request.build_absolute_uri(
        reverse("accounts:verify") + get_query_string(user) + f"&challenge={challenge}"
    )
    # An account without a language: the one chosen in this browser.
    with translation.override(supported(user.language) or translation.get_language()):
        subject = gettext("Your RCJ Scoreboard sign-in link")
        text = gettext(
            "Click the link below to sign in. The link works only in the browser where you "
            "requested it, and expires in 1 hour."
        )
    try:
        send_mail(
            subject=subject,
            message=f"{text}\n\n{verify_url}\n",
            from_email=None,
            recipient_list=[user.email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # A 500 would reveal which requests failed to send; keep the generic reply.
        logger.warning("send_mail failed for login link: %s", exc)
        return False
    request.session[SESSION_CHALLENGE_KEY] = challenge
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
        if user is not None and user.is_active and _send_login_link(request, user):
            _remember_next(request)
    return HttpResponseRedirect(reverse("accounts:login_sent"))


def _remember_next(request):
    next_url = safe_next_url(request)
    if next_url:
        request.session[SESSION_NEXT_KEY] = next_url
    else:
        # A stale value from an earlier request must not hijack this login.
        request.session.pop(SESSION_NEXT_KEY, None)


def login_sent(request):
    # Shown to every visitor while the ceiling is spent, whether or not they have an
    # account, so it says nothing about any one address.
    busy = _new_account_ceiling_reached(request, count=False)
    message = _BUSY_MESSAGE if busy else _SENT_MESSAGE
    return render(
        request,
        "accounts/login_sent.html",
        {
            "message": gettext(message),
            "new_accounts_busy": busy,
        },
    )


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
    user = get_user(request)
    if user is None:
        return render(request, "accounts/login_invalid.html", status=400)
    # Popped before login(), which flushes the session when switching users.
    next_url = request.session.pop(SESSION_NEXT_KEY, None)
    login(request, user)
    link_people(user)
    keep_on_account(request, user)
    if next_url:
        return HttpResponseRedirect(next_url)
    return HttpResponseRedirect(post_login_url(user))


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
