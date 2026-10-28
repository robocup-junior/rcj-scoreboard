"""Magic-link login bound to the requesting browser.

The login POST stores a random nonce in the session and emails a link
carrying the same nonce; verify accepts the sesame token only when the two
match, so a forwarded link is useless on another device. Sesame's
middleware stays disabled because it would authenticate ``?token=`` before
this challenge check runs.
"""

import logging
import re
import secrets
import smtplib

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
from django.views.decorators.http import require_http_methods
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_query_string, get_user

from core.ratelimit import client_ip

User = get_user_model()
logger = logging.getLogger(__name__)

SESSION_CHALLENGE_KEY = "login_challenge"
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]+")

# Same text on every POST outcome so responses cannot enumerate registered emails.
_GENERIC_SENT_MESSAGE = "If that email is registered, a login link has been sent."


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


def _site_mail_ceiling_reached(request) -> bool:
    """Count one login mail against the site-wide hourly ceiling; True once it is spent."""
    return is_ratelimited(
        request,
        group="login-mail-site",
        key=_site_mail_key,
        rate=_site_mail_rate,
        increment=True,
    )


def _get_or_create_user(email):
    """Look up (case-insensitively) or create a passwordless user; ``None`` if invalid."""
    try:
        validate_email(email)
    except ValidationError:
        return None
    user = User.objects.filter(email__iexact=email).first()
    if user is not None:
        return user
    try:
        with transaction.atomic():
            return User.objects.create_user(email=email)
    except IntegrityError:
        # A concurrent POST for the same new email won the insert.
        return User.objects.filter(email__iexact=email).first()


def _send_login_link(request, user, email) -> None:
    challenge = secrets.token_urlsafe(32)
    verify_url = request.build_absolute_uri(
        reverse("accounts:verify") + get_query_string(user) + f"&challenge={challenge}"
    )
    try:
        send_mail(
            subject="Your RCJ Scoreboard login link",
            message=(
                "Click the link below to sign in. The link works only in the "
                "browser where you requested it, and expires in 1 hour.\n\n"
                f"{verify_url}\n"
            ),
            from_email=None,
            recipient_list=[email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # A 500 would reveal which requests failed to send; keep the generic reply.
        logger.warning("send_mail failed for login link: %s", exc)
        return
    request.session[SESSION_CHALLENGE_KEY] = challenge


@require_http_methods(["GET", "POST"])
@ratelimit(key=client_ip, rate="20/h", method="POST", block=False)
@ratelimit(key=_rate_limit_email_key, rate="5/h", method="POST", block=False)
def login_view(request):
    if request.method == "GET":
        return render(request, "accounts/login.html")
    if getattr(request, "limited", False):
        return HttpResponse(
            "Too many login requests. Please try again later.",
            status=429,
            content_type="text/plain",
        )
    email = _normalise_email(request.POST.get("email"))
    # Timing parity: a PBKDF2 hash on every path swamps the lookup-vs-insert delta.
    make_password("dummy-for-timing-parity")
    user = _get_or_create_user(email)
    if user is not None:
        if _site_mail_ceiling_reached(request):
            # Same reply as a sent link, so the ceiling does not reveal anything either.
            logger.warning("login link not sent: site-wide hourly mail ceiling reached")
        else:
            _send_login_link(request, user, email)
    return HttpResponseRedirect(reverse("accounts:login_sent"))


def login_sent(request):
    return render(request, "accounts/login_sent.html", {"message": _GENERIC_SENT_MESSAGE})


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
    login(request, user)
    return HttpResponseRedirect(settings.LOGIN_REDIRECT_URL)


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
