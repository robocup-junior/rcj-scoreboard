"""A reply from an enquiry goes out as an e-mail and moves the enquiry on."""

import datetime
import smtplib

import pytest
from django.core import mail
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.enquiries import service
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage
from core.mail.models import OutboundEmail
from core.notifications import outbox
from core.tests.factories import UserFactory, make_applicant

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


@pytest.mark.sweep
@pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL rollout")
def test_previous_release_deletes_without_knowing_the_enquiry_tables(tournament, enquiry):
    """Load the previous release's models so Django only collects the relations it knew."""
    loader = MigrationExecutor(connection).loader
    old = loader.project_state([("core", "0007_application_flow")]).apps
    person = make_applicant(tournament=tournament, referee=False)
    question = service.open_enquiry(
        tournament,
        source=Enquiry.Source.QUESTION,
        from_email=person.email,
        body="When do I arrive?",
        person=person,
    )
    mailbox = EnquiryMailbox.objects.create(tournament=tournament)
    user = UserFactory()
    enquiry.asker = enquiry.assignee = user
    enquiry.save()
    outbound = OutboundEmail.objects.create(tournament=tournament, to_email=enquiry.from_email)
    reply = enquiry.messages.create(kind="out", author=user, outbound=outbound, body="At noon.")

    old.get_model("core", "Person").objects.get(pk=person.pk).delete()
    assert not Enquiry.objects.filter(pk=question.pk).exists()
    assert not question.messages.exists()

    old.get_model("core", "User").objects.get(pk=user.pk).delete()
    old.get_model("core", "OutboundEmail").objects.get(pk=outbound.pk).delete()
    enquiry.refresh_from_db()
    reply.refresh_from_db()
    assert enquiry.asker_id is None and enquiry.assignee_id is None
    assert reply.author_id is None and reply.outbound_id is None

    old.get_model("core", "Tournament").objects.get(pk=tournament.pk).delete()
    assert not EnquiryMailbox.objects.filter(pk=mailbox.pk).exists()
    assert not Enquiry.objects.filter(pk=enquiry.pk).exists()
    assert not EnquiryMessage.objects.filter(pk=reply.pk).exists()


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


@pytest.mark.sweep
def test_a_reply_goes_to_the_asker_names_the_mailbox_and_stays_text(
    host_client, host, enquiry, settings, monkeypatch
):
    """One test for the e-mail a staff reply sends: to the asker; moves the enquiry on (reply:
    in progress, reply and resolve: resolved); without a mailbox it says not to answer and with
    one it names it; refused by the mail server it is kept as not sent and the enquiry still
    waits; the text is escaped."""
    enquiry.tournament.is_public = True  # so the e-mail may name it
    enquiry.tournament.save()
    for number, (action, status) in enumerate(
        [("reply", Status.IN_PROGRESS), ("reply_resolve", Status.RESOLVED)]
    ):
        asked = enquiry if number == 0 else _asking(enquiry.tournament, f"Parking {number}")
        mail.outbox.clear()
        _reply(host_client, asked, action)

        (sent,) = mail.outbox
        assert sent.to == ["ada@example.org"], action
        assert sent.subject == f"Re: {asked.subject}", action
        assert "Behind the hall." in sent.body, action
        asked.refresh_from_db()
        assert (asked.status, asked.awaits_staff) == (status, False), action
        reply = asked.messages.last()
        assert (reply.kind, reply.author, reply.body) == ("out", host, "Behind the hall.")
        # Without a mailbox: do not answer it, go to the contact form.
        assert "Reply-To" not in sent.extra_headers
        assert "Please do not answer this e-mail." in sent.body
        assert f"/contact/?tournament={asked.tournament.slug}" in sent.body

    settings.ENQUIRY_MAILBOXES = {
        "help@example.org": {"host": "imap.example.org", "tournament_ids": [enquiry.tournament_id]}
    }
    EnquiryMailbox.objects.create(tournament=enquiry.tournament, address="help@example.org")
    mail.outbox.clear()
    _reply(host_client, _asking(enquiry.tournament, "Hotel"))
    (sent,) = mail.outbox
    assert sent.extra_headers["Reply-To"] == "help@example.org"
    assert "You can answer this e-mail." in sent.body

    mail.outbox.clear()
    page = _reply(
        host_client,
        _asking(enquiry.tournament, "Html"),
        body="<b>Bold</b> & <script>alert(1)</script>",
    )
    (sent,) = mail.outbox
    assert "<script>" not in sent.alternatives[0][0]
    assert "<script>alert(1)</script>" not in page.content.decode()

    def refuse(*args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    refused = _asking(enquiry.tournament, "Refused")
    with monkeypatch.context() as patch:
        patch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", refuse)
        page = _reply(host_client, refused).content.decode()
    assert "The reply was not sent" in page
    assert "reply, not sent" in page
    refused.refresh_from_db()
    assert (refused.status, refused.awaits_staff) == (Status.OPEN, True)


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
def test_the_reply_is_sent_after_the_tournament_lock_is_released(host_client, enquiry, monkeypatch):
    """A slow e-mail server must not hold the tournament lock: the send runs outside any
    transaction. The asker writing again meanwhile keeps the enquiry waiting."""
    from django.core.mail.backends.locmem import EmailBackend

    deliver = EmailBackend.send_messages
    seen = []

    def send(backend, messages):
        seen.append(connection.in_atomic_block)
        service.add_inbound(enquiry, from_email="ada@example.org", body="One more thing.")
        return deliver(backend, messages)

    monkeypatch.setattr(EmailBackend, "send_messages", send)

    _reply(host_client, enquiry)

    assert seen == [False]
    assert len(mail.outbox) == 1
    enquiry.refresh_from_db()
    assert (enquiry.status, enquiry.awaits_staff) == (Status.OPEN, True)
    assert enquiry.messages.get(kind="out").outbound.status == OutboundEmail.Status.SENT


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
