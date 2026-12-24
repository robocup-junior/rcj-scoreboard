"""Applying without signing in: the filled-in volunteer form waits for a mailed link.

:func:`hold_for_confirmation` keeps what a signed-out visitor sent and mails the link. Opening it
in the browser that sent the form confirms the address, signs the person in and sends the
application. Any other browser shows a button first: a mail scanner that opens links sends
nothing, and nobody is signed in to an address they do not recognise. The application is sent by
posting the kept form to the page it came from, so that page checks it as it checks every other.

No reply says whether an address has an account.
"""

import logging
import smtplib

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.core.mail import send_mail
from django.http import QueryDict
from django.shortcuts import redirect, render
from django.urls import resolve, reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe
from django_ratelimit.core import is_ratelimited

from core.forms.join import VolunteerForm
from core.i18n.choice import keep_on_account
from core.people.applications import UNDECIDED, applicant_person
from core.people.models import Person
from core.people.service import link_people
from core.people.unconfirmed import (
    KEPT_DAYS,
    keep_unconfirmed,
    token_hash,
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

logger = logging.getLogger(__name__)

#: The hash of the token this browser's last application waits for.
SESSION_KEY = "unconfirmed_application"
_LIMITS = (("client", client_ip, "20/h"), ("email", _rate_limit_email_key, "5/h"))
#: A filled-in form is a few kilobytes; anybody can post one, and it is stored.
_MAX_LENGTH = 100_000


def form_url(tournament, join_link=None) -> str:
    """The page an application is filled in on."""
    if join_link is not None:
        return reverse("core:join_code", args=[join_link.code])
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def hold_for_confirmation(request, form, tournament, *, join_link=None):
    """Keep a signed-out visitor's valid ``form`` and mail the link that sends it. Returns the
    redirect to "Check your email", or None with an error on the form."""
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
    user = _find_user(email)
    if user is None and _new_account_ceiling_reached(request, count=True):
        # No mail. The next page tells every visitor about the limit.
        logger.warning("application not kept: new-account hourly ceiling reached")
    elif user is None or user.is_active:
        kept, token = keep_unconfirmed(
            tournament, email=email, data=request.POST, join_link=join_link
        )
        if _send_link(request, kept, token):
            request.session[SESSION_KEY] = kept.token_hash
        else:
            kept.delete()
    return redirect("core:apply_sent")


def _send_link(request, kept, token) -> bool:
    url = request.build_absolute_uri(f"{reverse('core:apply_confirm')}?token={token}")
    names = {"tournament": kept.tournament.name}
    intro = (
        _(
            "You filled in an application to volunteer at %(tournament)s. Open this link to send "
            "it to the organizers. It also signs you in."
        )
        % names
    )
    outro = _(
        "The link works for %(days)s days. If this was not you, ignore this e-mail and nothing "
        "is sent."
    ) % {"days": KEPT_DAYS}
    try:
        send_mail(
            subject=_("Confirm your e-mail address - %(tournament)s") % names,
            message=f"{intro}\n\n{url}\n\n{outro}\n",
            from_email=None,
            recipient_list=[kept.email],
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        logger.warning("send_mail failed for an application link: %s", exc)
        return False
    return True


@require_safe
def apply_sent(request):
    return render(
        request,
        "accounts/apply_sent.html",
        {
            "new_accounts_busy": _new_account_ceiling_reached(request, count=False),
            "days": KEPT_DAYS,
        },
    )


@never_cache
@require_http_methods(["GET", "POST"])
def apply_confirm(request):
    token = (request.POST if request.method == "POST" else request.GET).get("token", "")
    kept = unconfirmed_by_token(token)
    if kept is None:
        return _invalid(request)
    if request.method == "GET" and not _same_browser(request, token, kept):
        return render(request, "accounts/apply_confirm.html", {"kept": kept, "token": token})
    user = _find_user(kept.email) or _create_user(kept.email)
    if user is None or not user.is_active:
        return _invalid(request)
    login(request, user, backend=settings.AUTHENTICATION_BACKENDS[0])
    link_people(user)
    keep_on_account(request, user)
    response = _send_application(request, kept)
    # Last: an application whose sending crashed can be sent again with the same link.
    kept.delete()
    return response


def _invalid(request):
    return render(request, "accounts/apply_invalid.html", {"days": KEPT_DAYS}, status=400)


def _same_browser(request, token, kept) -> bool:
    """This browser sent the form, and nobody else is signed in here."""
    if request.session.get(SESSION_KEY) != token_hash(token):
        return False
    return not request.user.is_authenticated or _normalise_email(request.user.email) == kept.email


def _send_application(request, kept):
    """Post the kept form to its page as the person who is now signed in."""
    tournament, page = kept.tournament, form_url(kept.tournament, kept.join_link)
    person = applicant_person(tournament, request.user)
    if person is not None and person.status in (*UNDECIDED, Person.Status.APPROVED):
        # They knew nothing of it when they filled the form in, so it replaces nothing.
        messages.info(
            request,
            _(
                "You already applied at %(tournament)s or are a volunteer there, so this "
                "application was not sent and nothing changed. You can change your details here."
            )
            % {"tournament": tournament.name},
        )
        return redirect(page)
    posted = QueryDict(mutable=True)
    for name, values in kept.data.items():
        posted.setlist(name, values)
    # The signed-out page could not say that the organizers already have a record of them.
    posted["token"] = VolunteerForm.application_token(tournament, person)
    match = resolve(page)
    request.method, request.POST = "POST", posted
    request.path = request.path_info = page
    request.resolver_match = match
    return match.func(request, *match.args, **match.kwargs)
