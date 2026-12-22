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


@pytest.mark.parametrize(
    ("action", "status"),
    [("reply", Status.IN_PROGRESS), ("reply_resolve", Status.RESOLVED)],
)
def test_a_reply_is_sent_to_the_asker_and_the_enquiry_stops_waiting(
    host_client, host, enquiry, action, status
):
    _reply(host_client, enquiry, action)

    (sent,) = mail.outbox
    assert sent.to == ["ada@example.org"]
    assert sent.subject == "Re: Parking"
    assert "Behind the hall." in sent.body
    enquiry.refresh_from_db()
    assert (enquiry.status, enquiry.awaits_staff) == (status, False)
    reply = enquiry.messages.last()
    assert (reply.kind, reply.author, reply.body) == ("out", host, "Behind the hall.")


def test_a_reply_names_the_mailbox_as_the_address_to_answer(host_client, enquiry, settings):
    settings.ENQUIRY_MAILBOXES = {
        "help@example.org": {"host": "imap.example.org", "tournament_ids": [enquiry.tournament_id]}
    }
    EnquiryMailbox.objects.create(tournament=enquiry.tournament, address="help@example.org")

    _reply(host_client, enquiry)

    (sent,) = mail.outbox
    assert sent.extra_headers["Reply-To"] == "help@example.org"
    assert "You can answer this e-mail." in sent.body


def test_without_a_mailbox_the_reply_says_not_to_answer_it(host_client, enquiry):
    _reply(host_client, enquiry)

    (sent,) = mail.outbox
    assert "Reply-To" not in sent.extra_headers
    assert "Please do not answer this e-mail." in sent.body
    assert f"/t/{enquiry.tournament.slug}/contact/" in sent.body


def test_a_reply_the_mail_server_refuses_is_kept_as_not_sent_and_the_enquiry_still_waits(
    host_client, enquiry, monkeypatch
):
    def refuse(*args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    monkeypatch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", refuse)

    page = _reply(host_client, enquiry).content.decode()

    assert "The reply was not sent" in page
    assert "reply, not sent" in page
    enquiry.refresh_from_db()
    assert (enquiry.status, enquiry.awaits_staff) == (Status.OPEN, True)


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


@pytest.mark.parametrize(
    ("action", "follow_up", "status"),
    [
        ("reply", False, Status.IN_PROGRESS),
        ("reply_resolve", False, Status.RESOLVED),
        ("reply_resolve", True, Status.OPEN),
    ],
)
def test_a_reply_left_unsent_by_a_crash_is_sent_by_the_outbox_later(
    host_client, enquiry, settings, monkeypatch, action, follow_up, status
):
    settings.PUBLIC_BASE_URL = "https://scores.example.org"

    # Interrupt the request after committing the reply, before contacting the mail server.
    def crash(*args, **kwargs):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service, "deliver_reply", crash)
        with pytest.raises(RuntimeError, match="interrupted"):
            _reply(host_client, enquiry, action)
    reply = enquiry.messages.get(kind="out")
    if follow_up:
        service.add_inbound(enquiry, from_email="ada@example.org", body="Which entrance?")

    outbox.drain()
    assert mail.outbox == []  # still claimed by the request that queued it

    outbox.drain(now=timezone.now() + outbox.CLAIM_TTL + datetime.timedelta(minutes=1))
    (sent,) = mail.outbox
    assert sent.extra_headers["Message-ID"] == reply.message_id
    reply.outbound.refresh_from_db()
    assert reply.outbound.status == OutboundEmail.Status.SENT
    enquiry.refresh_from_db()
    assert (enquiry.status, enquiry.awaits_staff) == (status, follow_up)


def test_recovering_an_old_resolve_does_not_override_a_newer_reply(host, enquiry, settings):
    settings.PUBLIC_BASE_URL = "https://scores.example.org"
    service.queue_reply(enquiry, host, "We found parking.", resolve=True)
    service.deliver_reply(service.queue_reply(enquiry, host, "We still need the licence plate."))

    outbox.drain(now=timezone.now() + outbox.CLAIM_TTL + datetime.timedelta(minutes=1))

    enquiry.refresh_from_db()
    assert len(mail.outbox) == 2
    assert (enquiry.status, enquiry.awaits_staff) == (Status.IN_PROGRESS, False)


def test_outbox_does_not_send_a_reply_to_a_mailbox_that_changed_hands(host, enquiry, settings):
    settings.PUBLIC_BASE_URL = "https://scores.example.org"
    address = "help@example.org"
    settings.ENQUIRY_MAILBOXES = {
        address: {"host": "imap.example.org", "tournament_ids": [enquiry.tournament_id]}
    }
    EnquiryMailbox.objects.create(tournament=enquiry.tournament, address=address)
    reply = service.queue_reply(enquiry, host, "Behind the hall.")
    settings.ENQUIRY_MAILBOXES = {}

    outbox.drain(now=timezone.now() + outbox.CLAIM_TTL + datetime.timedelta(minutes=1))

    assert not mail.outbox
    enquiry.refresh_from_db()
    reply.outbound.refresh_from_db()
    assert enquiry.awaits_staff and reply.outbound.status == OutboundEmail.Status.DROPPED


def test_a_reply_is_shown_as_text_never_as_html(host_client, enquiry):
    page = _reply(host_client, enquiry, body="<b>Bold</b> & <script>alert(1)</script>")

    (sent,) = mail.outbox
    html = sent.alternatives[0][0]
    assert "<script>" not in html
    assert "<script>alert(1)</script>" not in page.content.decode()
