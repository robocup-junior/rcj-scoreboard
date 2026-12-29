"""Questions without a tournament ("None / other" on the contact page): telling the site admins,
answering, and handing one to a tournament. ``OutboundEmail`` belongs to a tournament, so these
e-mails are sent directly."""

import logging
import smtplib
import time

from django.conf import settings
from django.core.mail import get_connection, send_mail
from django.db import connection, transaction
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext

from core.archive import lock_tournament
from core.concurrency import Stale, posted_token_matches, snapshot_token
from core.enquiries import access, service
from core.enquiries.models import Enquiry, EnquiryMessage
from core.mail.volunteer_texts import full_url
from core.models import User

logger = logging.getLogger(__name__)

SEND_ERRORS = (ValueError, smtplib.SMTPException, OSError)


def _hang_up(mailer) -> None:
    try:
        mailer.close()
    except SEND_ERRORS as exc:
        logger.warning("Closing the mail connection failed: %s", exc)


def tell_site_admins(enquiry) -> None:
    """One e-mail to each site admin, without the question itself. The sidebar's number carries
    the news too, so a mail outage does not fail the visitor's request. The visitor waits for
    these e-mails: they share one connection, and once ``EMAIL_TIMEOUT`` seconds have passed no
    further one starts. Test mode (``MAIL_TEST_MODE``) sends nothing."""
    if settings.MAIL_TEST_MODE:
        logger.info("Test mode: no notice to the site admins about enquiry %s", enquiry.pk)
        return
    link = full_url(reverse("core:question_detail", kwargs={"pk": enquiry.pk}))
    with translation.override("en"):
        topic = enquiry.get_category_display()
    body = (
        "Someone sent a question on the contact page and named no tournament.\n\n"
        f"Topic: {topic}\n\n"
        f"Read it, answer it or hand it to a tournament: {link}\n"
    )
    admins = User.objects.filter(is_active=True, is_superuser=True).exclude(email="")
    emails = list(admins.values_list("email", flat=True))
    deadline = time.monotonic() + settings.EMAIL_TIMEOUT
    mailer = get_connection()
    try:
        for number, email in enumerate(emails):
            if time.monotonic() >= deadline:
                left = len(emails) - number
                logger.warning("Out of time: %s site admins got no notice of a question", left)
                break
            try:
                mailer.open()  # does nothing while it is open
                send_mail(
                    "New question on the contact page", body, None, [email], connection=mailer
                )
            except SEND_ERRORS as exc:
                logger.warning("send_mail to %s failed for a contact page question: %s", email, exc)
                _hang_up(mailer)
    finally:
        _hang_up(mailer)


def page_token(enquiry) -> str:
    """What a question's page posts back. Another one once somebody answered."""
    return snapshot_token(enquiry, {"last_message_at": enquiry.last_message_at})


def _locked(pk, posted) -> Enquiry | None:
    """The question for a change; None once someone handed it over or deleted it. Raises
    ``Stale`` when somebody answered since the page that sent ``posted`` was opened."""
    enquiry = access.without_tournament().select_for_update(of=("self",)).filter(pk=pk).first()
    if enquiry is not None and not posted_token_matches(page_token(enquiry), posted):
        raise Stale(enquiry)
    return enquiry


def _footer(enquiry) -> str:
    language = getattr(enquiry.asker, "language", "") or settings.LANGUAGE_CODE
    with translation.override(language):
        return gettext("Please do not answer this e-mail. To write to us again, use %(link)s") % {
            "link": full_url(reverse("core:contact"))
        }


@transaction.atomic
def answer(pk, author, body: str, posted) -> bool:
    """Send ``body`` to the asker and mark the question done; False when it is gone. The row is
    locked while the e-mail goes out, so of two admins who opened the same page the second gets
    ``Stale``. The answer is written before it is sent, so nothing can refuse it afterwards.
    Raises one of ``SEND_ERRORS`` when the e-mail was not sent, and keeps nothing.
    Test mode (``MAIL_TEST_MODE``) keeps the answer and delivers nothing, as for a tournament."""
    enquiry = _locked(pk, posted)
    if enquiry is None:
        return False
    body = service.clean_text(body)
    service.add_reply(enquiry, author, body)
    enquiry.awaits_staff = False
    enquiry.status = Enquiry.Status.RESOLVED
    enquiry.save(update_fields=["awaits_staff", "status", "last_message_at"])
    # The foreign keys are deferred to the commit. Checking them now also locks the author's
    # account, so a delete of it waits until the answer is sent and committed.
    connection.check_constraints([EnquiryMessage._meta.db_table])
    if settings.MAIL_TEST_MODE:
        logger.info("Test mode: no answer mail for enquiry %s", enquiry.pk)
    else:
        send_mail(
            f"Re: {enquiry.subject}", f"{body}\n\n{_footer(enquiry)}\n", None, [enquiry.from_email]
        )
    return True


@transaction.atomic
def hand_over(pk, tournament, author, note: str, posted) -> bool:
    """The question becomes an enquiry of ``tournament``; False when it is gone, ``Stale`` when
    somebody answered it."""
    lock_tournament(tournament.pk)
    enquiry = _locked(pk, posted)
    if enquiry is None:
        return False
    filed = service.filed(tournament, enquiry.asker, enquiry.from_email, enquiry.category)
    enquiry.tournament = tournament
    enquiry.person = filed["person"]
    enquiry.category, enquiry.sport = filed["category"], filed["sport"]
    enquiry.unknown_sender = enquiry.person is None and not enquiry.asker_id
    enquiry.save()
    text = "Handed over by a site admin: it came from the contact page and named no tournament."
    service.add_note(enquiry, author, f"{text}\n\n{note}" if note else text)
    return True


@transaction.atomic
def delete(pk, posted) -> bool:
    """False when the question is gone, ``Stale`` when somebody answered it."""
    enquiry = _locked(pk, posted)
    if enquiry is None:
        return False
    enquiry.delete()
    return True
