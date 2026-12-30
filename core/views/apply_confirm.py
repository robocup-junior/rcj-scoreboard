"""Applying without signing in: the filled-in volunteer form waits for a mailed link.

:func:`hold_for_confirmation` keeps what a signed-out visitor sent and mails the link. Opening it
in the browser that sent the form confirms the address, signs the person in and sends the
application. The link signs in only where a sign-in link would (:func:`_may_sign_in`); anywhere
else the person signs in the usual way first and then comes back to it. Any other browser also
shows a button before it sends: a mail scanner that opens links sends nothing. The application is
sent by posting the kept form to the page it came from, so that page checks it as it checks every
other. Only an application that is there afterwards uses the link up: one that was refused or shown
again with errors can be opened again.

Without an account for the address, none is made: the application is sent for a
:class:`~core.people.applications.Guest`, and nobody is signed in. Only a join link that accepts
at once makes one, for the roles it gives.

No reply says whether an address has an account.
"""

import logging
import smtplib
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.models import AnonymousUser
from django.core.mail import send_mail
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import resolve, reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe
from django_ratelimit.core import is_ratelimited

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.forms.join import VolunteerForm
from core.i18n.choice import keep_on_account
from core.people.applications import UNDECIDED, Guest, applicant_person
from core.people.models import Person
from core.people.service import link_people
from core.people.unconfirmed import (
    KEPT_DAYS,
    keep_unconfirmed,
    unconfirmed_by_token,
)
from core.ratelimit import client_ip
from core.views.auth import (
    _create_user,
    _find_user,
    _new_account_ceiling_reached,
    _normalise_email,
    _rate_limit_email_key,
)
from core.web.nav import append_next

logger = logging.getLogger(__name__)

#: The hash of the token this browser's last application waits for.
SESSION_KEY = "unconfirmed_application"
_LIMITS = (("client", client_ip, "20/h"), ("email", _rate_limit_email_key, "5/h"))
#: A filled-in form is a few kilobytes; anybody can post one, and it is stored.
_MAX_LENGTH = 100_000
#: Someone with an application in one of these sends no second one.
_APPLIED = (*UNDECIDED, Person.Status.APPROVED)


def form_url(tournament, join_link=None) -> str:
    """The page an application is filled in on."""
    if join_link is not None:
        return reverse("core:join_code", args=[join_link.code])
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def hold_for_confirmation(request, form, tournament, *, join_link=None):
    """Keep a signed-out visitor's valid ``form`` and mail the link that sends it. Returns the
    redirect to "Check your email", or None with an error on the form. Raises
    ``TournamentArchived`` when the tournament was archived since the page checked it."""
    if len(request.POST.urlencode()) > _MAX_LENGTH:
        form.add_error(None, _("This application is too long to send."))
        return None
    # A list: every limit counts the request, also when an earlier one is reached.
    limited = [
        is_ratelimited(
            request, group=f"core.apply.signed_out.{name}", key=key, rate=rate, increment=True
        )
        for name, key, rate in _LIMITS
    ]
    if any(limited):
        form.add_error(None, _("Too many applications were sent. Please try again later."))
        return None
    email = _normalise_email(form.cleaned_data["email"])
    kept = None
    with transaction.atomic():
        # First, for every address: a refusal must not tell which ones would get a mail.
        lock_tournament(tournament.pk)
        user = _find_user(email)
        if user is None and _new_account_ceiling_reached(request, count=True):
            # No mail. The next page tells every visitor that there is a limit.
            logger.warning("application not kept: new-account hourly ceiling reached")
        elif user is None or user.is_active:
            kept, token = keep_unconfirmed(
                tournament, email=email, data=request.POST, join_link=join_link
            )
    # Every visitor gets a session cookie, so it does not tell which address got a mail.
    request.session.setdefault(SESSION_KEY, "")
    if kept is not None:
        if _send_link(request, kept, token, guest=_as_guest(kept, user)):
            request.session[SESSION_KEY] = kept.token_hash
        else:
            kept.delete()
    return redirect("core:apply_sent")


def _as_guest(kept, user) -> bool:
    """``kept`` is sent without an account: its address has none (``user``) and it needs none."""
    return user is None and not (kept.join_link and kept.join_link.approves_at_once)


def _send_link(request, kept, token, *, guest) -> bool:
    url = request.build_absolute_uri(f"{reverse('core:apply_confirm')}?token={token}")
    names = {"tournament": kept.tournament.name}
    # The mail goes to the address itself, so it may say whether there is an account.
    guest_intro = _(
        "You filled in an application to volunteer at %(tournament)s. Open this link to send it "
        "to the organizers. We do not make an account for you."
    )
    account_intro = _(
        "You filled in an application to volunteer at %(tournament)s. Open this link to send "
        "it to the organizers. If you open it within 1 hour in the browser where you filled "
        "the form in, it also signs you in. Otherwise you sign in first."
    )
    intro = (guest_intro if guest else account_intro) % names
    outro = _(
        "The link works for %(days)s days. If this was not you, ignore this email and nothing "
        "is sent."
    ) % {"days": KEPT_DAYS}
    try:
        send_mail(
            subject=_("Confirm your email address - %(tournament)s") % names,
            message=f"{intro}\n\n{url}\n\n{outro}\n",
            from_email=None,
            recipient_list=[kept.email],
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # The text of the exception can hold the address.
        logger.warning("send_mail failed for an application link: %s", type(exc).__name__)
        return False
    return True


@require_safe
def apply_sent(request):
    # Never says whether the limit on new accounts is reached: only an address without an account
    # counts, so the page would tell which kind the last one was.
    return render(request, "accounts/apply_sent.html", {"days": KEPT_DAYS})


@require_safe
def apply_done(request):
    """After an application without an account was sent. The same page for everybody."""
    return render(request, "accounts/apply_done.html")


@never_cache
@require_http_methods(["GET", "POST"])
def apply_confirm(request):
    token = (request.POST if request.method == "POST" else request.GET).get("token", "")
    kept = unconfirmed_by_token(token)
    if kept is None:
        return _invalid(request)
    user = _find_user(kept.email)
    if user is not None and not user.is_active:
        return _invalid(request)
    same_browser = request.session.get(SESSION_KEY) == kept.token_hash
    anonymous = not request.user.is_authenticated
    signed_in = not anonymous and _normalise_email(request.user.email) == kept.email
    guest = _as_guest(kept, user)
    context = {"kept": kept, "token": token, "signed_in": signed_in, "guest": guest}
    if guest:
        if request.method == "GET" and not (same_browser and anonymous):
            return render(request, "accounts/apply_confirm.html", context)
        return _send_as_guest(request, kept)
    if not signed_in and not (same_browser and _may_sign_in(kept, user)):
        here = f"{reverse('core:apply_confirm')}?token={token}"
        context["sign_in_url"] = append_next(reverse("accounts:login"), here)
        return render(request, "accounts/apply_confirm.html", context)
    if request.method == "GET" and not (same_browser and (anonymous or signed_in)):
        return render(request, "accounts/apply_confirm.html", context)
    user = user or _create_user(kept.email)
    if user is None:
        return _invalid(request)
    if not signed_in:
        login(request, user, backend=settings.AUTHENTICATION_BACKENDS[0])
    # The activity log took its actor when the request began, before the sign-in.
    with audit_context(actor=user):
        link_people(user)
        keep_on_account(request, user)
        response = _send_application(request, kept)
        # Last: an application that was refused (requests are closed, too many sent), has errors
        # or whose sending crashed can be sent again with the same link.
        person = applicant_person(kept.tournament, user)
        if person is not None and person.status in _APPLIED:
            kept.delete()
    return response


def _send_as_guest(request, kept):
    if request.user.is_authenticated:
        logout(request)  # somebody else, on the same computer: this is not their application
    request.user = AnonymousUser()
    request.confirmed_guest = guest = Guest(kept.email)
    # The activity log took its actor when the request began: whoever was signed in then.
    with audit_context(actor=None):
        response = _send_application(request, kept)
        # As with an account: what was refused or has errors can be sent again with the same link.
        person = applicant_person(kept.tournament, guest)
        if person is not None and person.status in _APPLIED:
            kept.delete()
    return response


def _invalid(request):
    return render(request, "accounts/apply_invalid.html", {"days": KEPT_DAYS}, status=400)


def _may_sign_in(kept, user) -> bool:
    """The link is as fresh as a sign-in link must be: not past its lifetime, and ``user`` (None:
    no account yet) has not signed in since it was mailed. The caller checks the browser."""
    if kept.created_at <= timezone.now() - timedelta(seconds=settings.SESAME_MAX_AGE):
        return False
    return user is None or user.last_login is None or user.last_login < kept.created_at


def _send_application(request, kept):
    """Post the kept form to its page as the person who is now signed in."""
    tournament, page = kept.tournament, form_url(kept.tournament, kept.join_link)
    guest = getattr(request, "confirmed_guest", None)
    person = applicant_person(tournament, guest or request.user)
    if person is not None and person.status in _APPLIED:
        # They knew nothing of it when they filled the form in, so it replaces nothing.
        if guest is not None:
            messages.info(
                request,
                _(
                    "You already applied at %(tournament)s or are a volunteer there, so this "
                    "application was not sent and nothing changed. Sign in with the same email "
                    "address to see or change your details."
                )
                % {"tournament": tournament.name},
            )
            return redirect(page)
        messages.info(
            request,
            _(
                "You already applied at %(tournament)s or are a volunteer there, so this "
                "application was not sent and nothing changed. You can change your details here."
            )
            % {"tournament": tournament.name},
        )
        return redirect(page)
    # Read while the request is still a GET: Django loads POST and FILES together, so a later first
    # read of FILES would empty the POST set below. Then emptied: only the kept form is sent, never
    # a field added while confirming.
    posted = request.POST.copy()
    posted.clear()
    for name, values in kept.data.items():
        posted.setlist(name, values)
    # The signed-out page could not say that the organizers already have a record of them.
    posted["token"] = VolunteerForm.application_token(tournament, person)
    posted["filled_in_signed_out"] = "on"
    match = resolve(page)
    request.method, request.POST = "POST", posted
    request.path = request.path_info = page
    request.resolver_match = match
    return match.func(request, *match.args, **match.kwargs)
