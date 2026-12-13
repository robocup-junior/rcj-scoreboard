"""A reply from an enquiry goes out as an e-mail and moves the enquiry on."""

import smtplib

import pytest
from django.core import mail
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry, EnquiryMailbox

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


def test_a_reply_names_the_mailbox_as_the_address_to_answer(host_client, enquiry):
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


def test_a_reply_is_shown_as_text_never_as_html(host_client, enquiry):
    page = _reply(host_client, enquiry, body="<b>Bold</b> & <script>alert(1)</script>")

    (sent,) = mail.outbox
    html = sent.alternatives[0][0]
    assert "<script>" not in html
    assert "<script>alert(1)</script>" not in page.content.decode()
