"""Magic-link login bound to the requesting browser.

The login POST stores a random nonce in the session and emails a link
carrying the same nonce; verify accepts the sesame token only when the two
match, so a forwarded link is useless on another device. A validated ``next``
rides along in the same session so verify can return the user to the page
that sent them. Sesame's middleware stays disabled because it would
authenticate ``?token=`` before this challenge check runs.
"""

import logging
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
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_query_string, get_user

from core.nav import safe_next_url
from core.ratelimit import client_ip

User = get_user_model()
logger = logging.getLogger(__name__)

SESSION_CHALLENGE_KEY = "login_challenge"
# Where verify sends the user; set only from a ``safe_next_url``-validated value.
SESSION_NEXT_KEY = "login_next"

# Same text on every POST outcome so responses cannot enumerate registered emails.
_GENERIC_SENT_MESSAGE = "If that email is registered, a login link has been sent."


def _normalise_email(raw):
    return (raw or "").strip().lower()


def _rate_limit_email_key(_group, request):
    # Normalised so casing / whitespace variants share one per-email bucket.
    return _normalise_email(request.POST.get("email"))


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


def _send_login_link(request, user, email) -> bool:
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
            "Too many login requests. Please try again later.",
            status=429,
            content_type="text/plain",
        )
    email = _normalise_email(request.POST.get("email"))
    # Timing parity: a PBKDF2 hash on every path swamps the lookup-vs-insert delta.
    make_password("dummy-for-timing-parity")
    user = _get_or_create_user(email)
    if user is not None and _send_login_link(request, user, email):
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
    return render(request, "accounts/login_sent.html", {"message": _GENERIC_SENT_MESSAGE})


@require_http_methods(["GET"])
def verify_view(request):
    # Popping first makes the challenge single-use.
    session_challenge = request.session.pop(SESSION_CHALLENGE_KEY, None)
    url_challenge = request.GET.get("challenge")
    if (
        not session_challenge
        or not url_challenge
        or not secrets.compare_digest(session_challenge, url_challenge)
    ):
        return render(request, "accounts/login_invalid.html", status=400)
    user = get_user(request)
    if user is None:
        return render(request, "accounts/login_invalid.html", status=400)
    # Popped before login(), which flushes the session when switching users.
    next_url = request.session.pop(SESSION_NEXT_KEY, None)
    login(request, user)
    return HttpResponseRedirect(next_url or settings.LOGIN_REDIRECT_URL)


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
