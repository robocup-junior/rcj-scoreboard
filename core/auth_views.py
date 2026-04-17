"""Magic-link auth views (§10.1).

Flow: the login form sets an HttpOnly ``login_challenge`` nonce cookie
AND emails a magic link whose URL carries the same nonce. The verify
view accepts the link only if the cookie's nonce equals the query
param — so a link forwarded to another browser/device cannot log the
attacker in. Tokens are one-time and expire after 1 hour.
"""

import secrets

from django.conf import settings
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.hashers import make_password
from django.core.mail import send_mail
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_query_string, get_user

User = get_user_model()

LOGIN_CHALLENGE_COOKIE = "login_challenge"
_CHALLENGE_MAX_AGE = settings.SESAME_MAX_AGE  # cookie expires with the token

# Generic response for the POST path — identical text on every branch
# (existing user, new user, missing field, rate-limited post-send) so an
# attacker cannot enumerate emails by comparing response bodies.
_GENERIC_SENT_MESSAGE = "If that email is registered, a login link has been sent."


@require_http_methods(["GET", "POST"])
@ratelimit(key="ip", rate="20/h", method="POST", block=False)
@ratelimit(key="post:email", rate="5/h", method="POST", block=False)
def login_view(request):
    """GET: render the email form. POST: send the magic link + set cookie."""
    if request.method == "GET":
        return render(request, "accounts/login.html")

    if getattr(request, "limited", False):
        return HttpResponse(
            "Too many login requests. Please try again later.",
            status=429,
            content_type="text/plain",
        )

    email = (request.POST.get("email") or "").strip().lower()

    # Enumeration-safe path: always run both branches, regardless of
    # whether the email exists. ``get_or_create`` creates a shell user
    # on first sight (they still have no TournamentMembership, so they
    # cannot do anything until an admin grants a role — spec §10.3).
    # The ``make_password`` call is a deliberate timing-equaliser: PBKDF2
    # takes ~100ms and swamps the lookup-vs-insert timing delta.
    make_password("dummy-for-timing-parity")
    user = None
    if email:
        user, _created = User.objects.get_or_create(email=email)

    if user is not None:
        challenge = secrets.token_urlsafe(32)
        token_qs = get_query_string(user)  # "?sesame=…" by default; we renamed to token
        verify_url = request.build_absolute_uri(
            reverse("accounts:verify") + token_qs + f"&challenge={challenge}"
        )
        send_mail(
            subject="Your RCJ Scoreboard login link",
            message=(
                "Click the link below to sign in. The link works only in the browser "
                "where you requested it, and expires in 1 hour.\n\n"
                f"{verify_url}\n"
            ),
            from_email=None,  # settings.DEFAULT_FROM_EMAIL
            recipient_list=[email],
            fail_silently=False,
        )

    response = HttpResponseRedirect(reverse("accounts:login_sent"))
    if user is not None:
        response.set_cookie(
            LOGIN_CHALLENGE_COOKIE,
            challenge,
            max_age=_CHALLENGE_MAX_AGE,
            httponly=True,
            secure=settings.SESSION_COOKIE_SECURE,
            samesite="Lax",
        )
    return response


def login_sent(request):
    return render(
        request,
        "accounts/login_sent.html",
        {"message": _GENERIC_SENT_MESSAGE},
    )


@require_http_methods(["GET"])
def verify_view(request):
    """Consume the magic-link token iff the browser presents the matching
    challenge cookie. One-time: sesame invalidates the token on success."""
    cookie_challenge = request.COOKIES.get(LOGIN_CHALLENGE_COOKIE)
    url_challenge = request.GET.get("challenge")

    if (
        not cookie_challenge
        or not url_challenge
        or not secrets.compare_digest(cookie_challenge, url_challenge)
    ):
        return render(request, "accounts/login_invalid.html", status=400)

    user = get_user(request)
    if user is None:
        return render(request, "accounts/login_invalid.html", status=400)

    login(request, user)

    response = HttpResponseRedirect(settings.LOGIN_REDIRECT_URL)
    response.delete_cookie(LOGIN_CHALLENGE_COOKIE)
    return response


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
