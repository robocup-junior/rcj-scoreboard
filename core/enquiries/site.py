"""Questions without a tournament ("None / other" on the contact page): telling the site admins,
answering, and handing one to a tournament. ``OutboundEmail`` belongs to a tournament, so these
e-mails are sent directly."""

import logging
import smtplib

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext

from core.archive import lock_tournament
from core.enquiries import access, service
from core.enquiries.models import Enquiry
from core.mail.volunteer_texts import full_url
from core.models import User

logger = logging.getLogger(__name__)

SEND_ERRORS = (ValueError, smtplib.SMTPException, OSError)


def tell_site_admins(enquiry) -> None:
    """One e-mail to each site admin, without the question itself. The sidebar's number carries
    the news too, so a mail outage does not fail the visitor's request."""
    link = full_url(reverse("core:question_detail", kwargs={"pk": enquiry.pk}))
    body = (
        "Someone sent a question on the contact page and named no tournament.\n\n"
        f"Topic: {enquiry.get_category_display()}\n\n"
        f"Read it, answer it or hand it to a tournament: {link}\n"
    )
    admins = User.objects.filter(is_active=True, is_superuser=True).exclude(email="")
    for email in admins.values_list("email", flat=True):
        try:
            send_mail("New question on the contact page", body, None, [email])
        except SEND_ERRORS as exc:
            logger.warning("send_mail failed for a contact page question: %s", exc)
            return


def _locked(pk) -> Enquiry | None:
    """The question for a change; None once someone handed it over or deleted it."""
    return access.without_tournament().select_for_update(of=("self",)).filter(pk=pk).first()


def _footer(enquiry) -> str:
    language = getattr(enquiry.asker, "language", "") or settings.LANGUAGE_CODE
    with translation.override(language):
        return gettext("Please do not answer this e-mail. To write to us again, use %(link)s") % {
            "link": full_url(reverse("core:contact"))
        }


@transaction.atomic
def answer(pk, author, body: str) -> bool:
    """Send ``body`` to the asker and mark the question done; False when it is gone. The row is
    locked while the e-mail goes out, so two admins do not both answer. Raises one of
    ``SEND_ERRORS`` when the e-mail was not sent, and keeps nothing."""
    enquiry = _locked(pk)
    if enquiry is None:
        return False
    body = service.clean_text(body)
    send_mail(
        f"Re: {enquiry.subject}", f"{body}\n\n{_footer(enquiry)}\n", None, [enquiry.from_email]
    )
    service.add_reply(enquiry, author, body)
    enquiry.awaits_staff = False
    enquiry.status = Enquiry.Status.RESOLVED
    enquiry.save(update_fields=["awaits_staff", "status", "last_message_at"])
    return True


@transaction.atomic
def hand_over(pk, tournament, author, note: str = "") -> bool:
    """The question becomes an enquiry of ``tournament``; False when it is gone."""
    lock_tournament(tournament.pk)
    enquiry = _locked(pk)
    if enquiry is None:
        return False
    if enquiry.asker_id:
        person = tournament.people.filter(user=enquiry.asker_id).first()
        filed = service.league_of(person, enquiry.category)
        enquiry.category, enquiry.sport = filed["category"], filed["sport"]
    else:
        person = service.person_with_address([tournament], enquiry.from_email)
    enquiry.tournament = tournament
    enquiry.person = person
    enquiry.unknown_sender = person is None and not enquiry.asker_id
    enquiry.save()
    text = "Handed over by a site admin: it came from the contact page and named no tournament."
    service.add_note(enquiry, author, f"{text}\n\n{note}" if note else text)
    return True


@transaction.atomic
def delete(pk) -> bool:
    enquiry = _locked(pk)
    if enquiry is None:
        return False
    enquiry.delete()
    return True
