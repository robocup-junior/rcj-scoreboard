"""Magic-link auth views (§10.1).

Flow: the login form stores a random nonce in the Django session AND
emails a magic link whose URL carries the same nonce. The verify view
pops the nonce from the session, compares it to the query param, and
accepts the login only on match. The session cookie is what binds a
link to its originating browser — an attacker who forwarded the URL
to another device has no matching session. Tokens are one-time and
expire after 1 hour.

Note: §10.1 mentions ``sesame.middleware.AuthenticationMiddleware`` as a
possible deployment option. We deliberately do NOT enable it globally:
the middleware would authenticate any request carrying ``?token=`` before
``verify_view`` runs its challenge check, defeating the browser-binding.
Calling ``sesame.utils.get_user(request)`` manually inside this view is
the correct pattern for this challenge-gated design.
"""

import logging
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
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_query_string, get_user

from core.ratelimit import client_ip

User = get_user_model()
logger = logging.getLogger(__name__)

SESSION_CHALLENGE_KEY = "login_challenge"

# Generic landing text — identical on every POST branch (existing user,
# new user, invalid email, rate-limited post-send) so response bodies
# cannot be used to enumerate registered emails.
_GENERIC_SENT_MESSAGE = "If that email is registered, a login link has been sent."


def _normalise_email(raw):
    """Canonical form used for lookup, rate-limit key, and mail recipient.

    ``strip().lower()`` matches ``User.save()`` in core/models.py so
    ``iexact`` lookups always find the stored row regardless of how the
    form was filled in. Empty string on falsy input keeps downstream
    code simple.
    """
    return (raw or "").strip().lower()


def _rate_limit_email_key(_group, request):
    """django-ratelimit callable-key: bucket by the normalised email so
    ``Target@x`` / ``target@x`` / `` target@x `` all hit the same 5/h
    counter. The raw ``post:email`` accessor did not normalise, letting
    an attacker bypass the per-email limit with casing variants."""
    return _normalise_email(request.POST.get("email"))


@require_http_methods(["GET", "POST"])
@ratelimit(key=client_ip, rate="20/h", method="POST", block=False)
@ratelimit(key=_rate_limit_email_key, rate="5/h", method="POST", block=False)
def login_view(request):
    """GET: render the email form. POST: send the magic link + store nonce."""
    if request.method == "GET":
        return render(request, "accounts/login.html")

    if getattr(request, "limited", False):
        return HttpResponse(
            "Too many login requests. Please try again later.",
            status=429,
            content_type="text/plain",
        )

    email = _normalise_email(request.POST.get("email"))

    # Timing-parity: always hash a dummy on the shared path so the
    # existing/new/invalid branches look identical from the outside.
    # PBKDF2 takes ~100ms and swamps any lookup-vs-insert delta.
    make_password("dummy-for-timing-parity")

    user = None
    try:
        validate_email(email)
    except ValidationError:
        # Invalid / empty input: fall through to the generic response
        # with no DB write and no mail. Returning 400 here would let an
        # attacker distinguish "input malformed" from "input accepted",
        # so keep the response identical to the happy path.
        pass
    else:
        # Case-insensitive lookup so a user stored as ``Foo@x`` (manual
        # admin insert, legacy data) still resolves when the form
        # carries ``foo@x``. The create path is wrapped in a savepoint
        # + IntegrityError catch: two concurrent POSTs for the same
        # brand-new email both miss the lookup, one INSERT wins, the
        # other raises on the `core_user_email_ci_uniq` constraint.
        # Re-fetching after the raise yields the winning row, so the
        # losing request still produces the generic 302 instead of 500.
        #
        # ``create_user`` (vs ``create``) sets an unusable password —
        # spec §10.1 is explicit that there are no passwords in v1, so
        # freshly-seeded shell users must never be password-loginable.
        user = User.objects.filter(email__iexact=email).first()
        if user is None:
            try:
                with transaction.atomic():
                    user = User.objects.create_user(email=email)
            except IntegrityError:
                # The competing INSERT should be visible now; if it
                # isn't (row deleted mid-race, or the integrity error
                # was something unrelated), fall through to the
                # generic response with no mail sent instead of 500.
                user = User.objects.filter(email__iexact=email).first()
                if user is None:
                    logger.warning(
                        "IntegrityError on create but no row visible on refetch",
                        extra={"email_hash": hash(email)},
                    )

    if user is not None:
        challenge = secrets.token_urlsafe(32)
        token_qs = get_query_string(user)  # ?token=… (SESAME_TOKEN_NAME)
        verify_url = request.build_absolute_uri(
            reverse("accounts:verify") + token_qs + f"&challenge={challenge}"
        )
        try:
            send_mail(
                subject="Your RCJ Scoreboard login link",
                message=(
                    "Click the link below to sign in. The link works only in the "
                    "browser where you requested it, and expires in 1 hour.\n\n"
                    f"{verify_url}\n"
                ),
                from_email=None,  # settings.DEFAULT_FROM_EMAIL
                recipient_list=[email],
                fail_silently=False,
            )
        except (ValueError, smtplib.SMTPException, OSError) as exc:
            # ValueError: Django 6 surfaces header-injection attempts
            # here (EmailValidator should have caught the same input
            # upstream — this is belt and braces).
            # SMTPException / OSError: SMTP backend is down, DNS
            # failed, connection refused, etc. A 500 here would (a)
            # break the enumeration-safety contract (attackers could
            # tell which requests failed to send) and (b) leak the
            # fact that the mail backend is unreachable. Swallow,
            # log, and fall through to the generic 302.
            logger.warning("send_mail failed for login link: %s", exc)
            user = None
        else:
            # Store the nonce server-side. The session cookie (set by
            # Django's session middleware) is what binds this login
            # attempt to the originating browser; the nonce itself is
            # matched against the query param at verify time.
            request.session[SESSION_CHALLENGE_KEY] = challenge

    return HttpResponseRedirect(reverse("accounts:login_sent"))


def login_sent(request):
    return render(request, "accounts/login_sent.html", {"message": _GENERIC_SENT_MESSAGE})


@require_http_methods(["GET"])
def verify_view(request):
    """Consume the magic-link token iff the browser's session carries
    the matching nonce. Popping first makes the challenge one-time:
    replay attempts find the session already drained.

    Concurrency note: ``request.session.pop`` + save is not atomic in
    Django's DB session backend. Two near-simultaneous verify requests
    on the *same* session (user double-clicking the link) can both
    observe the nonce before either save commits, and both succeed in
    logging in — producing two valid sessions for the same legitimate
    user. A dedicated ``LoginChallenge`` model with conditional DELETE
    would close this fully; the practical impact is zero (same user,
    same browser — not an attacker vector) so it's deferred.
    """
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

    login(request, user)
    return HttpResponseRedirect(settings.LOGIN_REDIRECT_URL)


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
