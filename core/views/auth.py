"""Sign-in by an e-mail with a code and a link, each from a library.

django-allauth makes the code, keeps it with the browser session and checks it. django-sesame
signs the link; its scope is a random value in that same session, so a link opened in another
browser signs nobody in and the page there says to type the code. What is ours: whose account an
address is (``_account_for``), and that link and code of one e-mail live, work once and die
together (``_redeem``).

allauth keeps e-mail addresses in a table of its own. Nothing here reads or fills it: the address
of an account is ``User.email`` alone.
"""

import logging
import re
import secrets
import smtplib
from urllib.parse import urlsplit

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.forms import ConfirmLoginCodeForm, RequestLoginCodeForm
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from allauth.account.utils import perform_login
from allauth.account.views import ConfirmLoginCodeView, RequestLoginCodeView
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import translation
from django.utils.decorators import method_decorator
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit
from sesame.utils import get_token, get_user

from core.i18n.choice import keep_on_account, supported
from core.people.service import link_people
from core.ratelimit import client_ip
from core.web.landing import post_login_url
from core.web.nav import append_next, safe_next_url

User = get_user_model()
logger = logging.getLogger(__name__)

# The e-mail this browser waits for: the link's ``scope`` and ``token`` (None when no e-mail was
# sent) and the page to go to, ``next``. Set for every address, so that it tells nothing.
SESSION_KEY = "sign_in"

# Per client address. A hall full of people shares one behind its Wi-Fi.
REQUEST_RATE = "200/h"
CODE_RATE = "600/h"
# Longer than the link (``SESAME_MAX_AGE``, 1 hour) and the code are good for.
_REMEMBER_SECONDS = 2 * 60 * 60

# One text for every reason (wrong, used, no tries left, no e-mail sent), so it does not tell
# whether a code exists for the address.
_BAD_CODE = gettext_lazy("That code did not work. Check it and try again.")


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


def _account_for(request, email):
    """The account a sign-in e-mail for ``email`` goes to, new if need be, or None for no e-mail:
    a deactivated account, or a new address past the hourly ceiling."""
    # Timing parity: a PBKDF2 hash on every path swamps the lookup-vs-insert delta.
    make_password("dummy-for-timing-parity")
    user = _find_user(email)
    if user is None:
        if _new_account_ceiling_reached(request, count=True):
            # The next page tells every visitor about the ceiling, so the reply does not
            # reveal whether an account exists.
            logger.warning("login account not created: new-account hourly ceiling reached")
        else:
            user = _create_user(email)
    return user if user is not None and user.is_active else None


def _get_or_create_user(email):
    """Look up (case-insensitively) or create a passwordless user; ``None`` if invalid.

    For staff-driven adds, which never count against the new-account ceiling.
    """
    if not _valid_email(email):
        return None
    return _find_user(email) or _create_user(email)


class SignInAdapter(DefaultAccountAdapter):
    """allauth's hooks (``ACCOUNT_ADAPTER``)."""

    error_messages = {**DefaultAccountAdapter.error_messages, "incorrect_code": _BAD_CODE}

    def is_safe_url(self, url):
        return bool(url) and url == safe_next_url(self.request)

    def add_message(self, *args, **kwargs):
        """Our pages say it themselves, in our languages."""

    def send_mail(self, template_prefix, email, context):
        user = _find_user(email)
        pending = self.request.session[SESSION_KEY]
        link = f"{reverse('accounts:verify')}?{settings.SESAME_TOKEN_NAME}={pending['token']}"
        context["link"] = self.request.build_absolute_uri(link)
        # An account without a language: the one chosen in this browser.
        with translation.override(supported(user.language) or translation.get_language()):
            try:
                super().send_mail(template_prefix, user.email, context)
            except (ValueError, smtplib.SMTPException, OSError) as exc:
                # A 500 would reveal which requests failed to send. The text of the exception
                # can hold the address.
                logger.warning("no sign-in e-mail sent: %s", type(exc).__name__)

    def post_login(self, request, user, *, redirect_url, **kwargs):
        link_people(user)
        keep_on_account(request, user)
        return HttpResponseRedirect(redirect_url or post_login_url(user))


def _claim(pending, what) -> bool:
    """True for the one request that gets ``what`` of this e-mail.

    In the shared cache, not the session, where allauth counts the tries: every request writes
    the whole session back, so parallel ones would undo each other's count.
    """
    return cache.add(f"sign-in:{pending['scope']}:{what}", 1, _REMEMBER_SECONDS)


def _claim_try(pending) -> bool:
    return any(
        _claim(pending, f"try{n}") for n in range(settings.ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS)
    )


def _redeem(request, token):
    """Sign in with ``token``, the one of the link and of the code beside it: the redirect, or
    None. It is void once the account signed in, was deactivated or changed its address."""
    pending = request.session.get(SESSION_KEY)
    user = (
        get_user(token, scope=pending["scope"], update_last_login=False)
        if pending and token
        else None
    )
    if user is None or not _claim(pending, "used"):
        return None
    del request.session[SESSION_KEY]
    return perform_login(request, user, redirect_url=pending["next"])


class LoginForm(RequestLoginCodeForm):
    def clean_email(self):
        """allauth would look the address up in its own table; see ``_account_for``."""
        return self.cleaned_data["email"]


@method_decorator(
    ratelimit(key=client_ip, rate=REQUEST_RATE, method="POST", block=False), "dispatch"
)
@method_decorator(
    ratelimit(key=_rate_limit_email_key, rate="5/h", method="POST", block=False), "dispatch"
)
class LoginView(RequestLoginCodeView):
    http_method_names = ("get", "head", "post")
    form_class = LoginForm
    template_name = "accounts/login.html"

    def post(self, request, *args, **kwargs):
        if request.limited:
            return self.render_to_response(self.get_context_data(too_many=True), status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        user = form._user = _account_for(self.request, form.cleaned_data["email"])
        scope = secrets.token_urlsafe(32)
        self.request.session[SESSION_KEY] = {
            "scope": scope,
            "token": get_token(user, scope) if user else None,
            "next": safe_next_url(self.request),
        }
        return super().form_valid(form)

    def get_success_url(self):
        # In the address, so that asking again keeps it.
        return append_next(reverse("accounts:login_sent"), safe_next_url(self.request))

    def get_context_data(self, **kwargs):
        next_url = safe_next_url(self.request)
        # Someone who scanned a referee join QR code should know why they are here.
        # Only the path is checked, so the page says nothing about whether the code works.
        joining = bool(next_url) and urlsplit(next_url).path.startswith(reverse("core:join"))
        return super().get_context_data(next_url=next_url, joining_as_referee=joining, **kwargs)


class CodeForm(ConfirmLoginCodeForm):
    def clean_code(self):
        code = re.sub(r"[\W_]", "", self.cleaned_data["code"])
        if not re.fullmatch(r"[A-Za-z]{8}", code):
            raise ValidationError(_BAD_CODE, code="no_code")
        self.cleaned_data["code"] = code
        return super().clean_code()


@method_decorator(sensitive_post_parameters("code"), "dispatch")
@method_decorator(ratelimit(key=client_ip, rate=CODE_RATE, method="POST", block=False), "dispatch")
class CodeView(ConfirmLoginCodeView):
    """The page after asking for the e-mail, where its code is typed."""

    http_method_names = ("get", "head", "post")
    form_class = CodeForm
    template_name = "accounts/login_sent.html"

    def dispatch(self, request, *args, **kwargs):
        if LOGIN_SESSION_KEY in request.session:  # allauth's entry, gone once the code is given up
            # allauth has this page for signed-out visitors only; here somebody signed in may
            # ask for an e-mail to another address, and stays signed in until its code is typed.
            request.user = AnonymousUser()
        response = super().dispatch(request, *args, **kwargs)
        given_up = getattr(response, "url", None) == reverse("accounts:login")
        if given_up and not request.user.is_authenticated:  # signed in, it is where they want to go
            # allauth gave the code up: too old, or no tries left. The link may still work.
            if request.method == "POST":
                messages.error(request, gettext("That code no longer works. Ask for a new e-mail."))
            response["Location"] = append_next(response.url, safe_next_url(request))
        return response

    def post(self, request, *args, **kwargs):
        if request.limited:
            # Without the typed code: the answer must not depend on it, as it costs no try.
            page = self.get_context_data(form=self.form_class(), too_many=True)
            return self.render_to_response(page, status=429)
        form = self.get_form()
        # allauth can also be set to send a new code from here, with a form that has no code.
        right = form.is_valid() and "code" in form.cleaned_data
        if form.has_error("code", "no_code") or form.has_error("code", "required"):
            return self.render_to_response(self.get_context_data(form=form))  # costs no try
        pending = request.session[SESSION_KEY]
        if _claim_try(pending) and right and (done := _redeem(request, pending["token"])):
            return done
        if right:
            form.add_error("code", _BAD_CODE)
        return self.form_invalid(form)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            next_url=safe_next_url(self.request),
            # Shown to every visitor while the ceiling is spent, whether or not they have an
            # account, so it says nothing about any one address.
            new_accounts_busy=_new_account_ceiling_reached(self.request, count=False),
            **kwargs,
        )


@never_cache
@require_http_methods(["GET"])
def verify_view(request):
    """The link of the e-mail. One that does not work leaves the browser's own one alive, or any
    page could kill a sign-in by sending the browser here."""
    return _redeem(request, request.GET.get(settings.SESAME_TOKEN_NAME, "")) or render(
        request, "accounts/login_invalid.html", status=400
    )


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return HttpResponseRedirect(reverse(settings.LOGOUT_REDIRECT_URL))
