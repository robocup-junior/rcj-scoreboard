"""A reply from an enquiry goes out as an e-mail and moves the enquiry on."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.enquiries import service
from core.enquiries.models import Enquiry, EnquiryMailbox
from core.mail.models import OutboundEmail
from core.notifications import outbox

pytestmark = pytest.mark.django_db

Status = Enquiry.Status


@pytest.fixture
def enquiry(tournament):
    return service.open_enquiry(
        tournament,
        source=Enquiry.Source.FORM,
        from_email="ada@example.org",
        subject="Parking",
        body="Where do I park?",
    )


def _reply(client, enquiry, action="reply", body="Behind the hall."):
    url = reverse(
        "tournament:mail_enquiry_detail",
        kwargs={"slug": enquiry.tournament.slug, "pk": enquiry.pk},
    )
    return client.post(url, {"action": action, "reply-body": body}, follow=True)


def _asking(tournament, subject="Parking"):
    return service.open_enquiry(
        tournament,
        source=Enquiry.Source.FORM,
        from_email="ada@example.org",
        subject=subject,
        body="Where do I park?",
    )


def test_the_outbox_sends_a_reply_left_unsent_by_a_crash_unless_it_is_stale(
    host_client, host, public_tournament, settings, monkeypatch
):
    """A request interrupted after committing the reply is recovered by the outbox once its claim
    expires: reply, reply and resolve, and resolve followed by a new question from the asker
    (the enquiry then waits again); an old resolve does not override a newer reply; a reply to
    a mailbox that changed hands is dropped."""
    tournament = public_tournament  # so the replies may name its mailbox
    settings.PUBLIC_BASE_URL = "https://scores.example.org"
    later = lambda: timezone.now() + outbox.CLAIM_TTL + datetime.timedelta(minutes=1)  # noqa: E731

    def crash(*args, **kwargs):
        raise RuntimeError("interrupted")

    for number, (action, follow_up, status) in enumerate(
        [
            ("reply", False, Status.IN_PROGRESS),
            ("reply_resolve", False, Status.RESOLVED),
            ("reply_resolve", True, Status.OPEN),
        ]
    ):
        enquiry = _asking(tournament, f"Crash {number}")
        mail.outbox.clear()
        with monkeypatch.context() as patch:
            patch.setattr(service, "deliver_reply", crash)
            with pytest.raises(RuntimeError, match="interrupted"):
                _reply(host_client, enquiry, action)
        reply = enquiry.messages.get(kind="out")
        if follow_up:
            service.add_inbound(enquiry, from_email="ada@example.org", body="Which entrance?")

        outbox.drain()
        assert mail.outbox == [], "still claimed by the request that queued it"

        outbox.drain(now=later())
        (sent,) = mail.outbox
        assert sent.extra_headers["Message-ID"] == reply.message_id, action
        reply.outbound.refresh_from_db()
        assert reply.outbound.status == OutboundEmail.Status.SENT
        enquiry.refresh_from_db()
        assert (enquiry.status, enquiry.awaits_staff) == (status, follow_up), (action, follow_up)

    enquiry = _asking(tournament, "Two replies")
    service.queue_reply(enquiry, host, "We found parking.", resolve=True)
    service.deliver_reply(service.queue_reply(enquiry, host, "We still need the licence plate."))
    mail.outbox.clear()
    outbox.drain(now=later())
    enquiry.refresh_from_db()
    assert len(mail.outbox) == 1
    assert (enquiry.status, enquiry.awaits_staff) == (Status.IN_PROGRESS, False)

    enquiry = _asking(tournament, "Changed hands")
    address = "help@example.org"
    settings.ENQUIRY_MAILBOXES = {
        address: {"host": "imap.example.org", "tournament_ids": [enquiry.tournament_id]}
    }
    EnquiryMailbox.objects.create(tournament=tournament, address=address)
    reply = service.queue_reply(enquiry, host, "Behind the hall.")
    settings.ENQUIRY_MAILBOXES = {}
    mail.outbox.clear()
    outbox.drain(now=later())
    assert not mail.outbox
    enquiry.refresh_from_db()
    reply.outbound.refresh_from_db()
    assert enquiry.awaits_staff and reply.outbound.status == OutboundEmail.Status.DROPPED
