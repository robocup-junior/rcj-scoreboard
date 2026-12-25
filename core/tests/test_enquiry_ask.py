"""Asking: the public contact form and a signed-in volunteer's question."""

import smtplib
import time
import types

import django_ratelimit.core
import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage
from core.mail.models import OutboundEmail
from core.tests.factories import UserFactory, make_applicant

pytestmark = pytest.mark.django_db

MESSAGE = {
    "name": "Ada Lovelace",
    "email": "ada@example.org",
    "category": "general",
    "sport": "",
    "subject": "Parking",
    "message": "Where do I park?",
    "website": "",
}


@pytest.fixture(autouse=True)
def _fresh_budget():
    cache.clear()  # the budget per hour outlives a test
    yield
    cache.clear()


def _url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def _signed_in(client, user=None):
    user = user or UserFactory()
    client.force_login(user)
    return user


def _show(host_client, tournament, enquiry):
    return host_client.get(
        reverse(
            "tournament:mail_enquiry_detail", kwargs={"slug": tournament.slug, "pk": enquiry.pk}
        )
    )


def test_the_public_contact_form_opens_an_enquiry_for_staff(
    host_client, public_tournament, monkeypatch
):
    """The contact form: opens an enquiry and sends no e-mail; a league message names the
    league; a program filling the hidden field is told "sent" and nothing is kept; a typed
    address of a volunteer is shown as theirs and as unproven; five messages an hour from one
    address."""
    client = Client()  # signed out; host_client is another client
    url = _url("contact", public_tournament)
    response = client.post(url, MESSAGE, follow=True)

    enquiry = Enquiry.objects.get()
    assert (enquiry.tournament, enquiry.source) == (public_tournament, Enquiry.Source.FORM)
    assert (enquiry.from_name, enquiry.from_email) == ("Ada Lovelace", "ada@example.org")
    assert (enquiry.subject, enquiry.category) == ("Parking", Enquiry.Category.GENERAL)
    assert enquiry.unknown_sender
    assert enquiry.awaits_staff
    assert enquiry.messages.get().body == "Where do I park?"
    assert "Sent. We answer by e-mail." in response.content.decode()
    assert mail.outbox == []

    refused = client.post(url, MESSAGE | {"category": "league"})
    assert "Choose the league." in refused.content.decode()
    assert Enquiry.objects.count() == 1
    client.post(url, MESSAGE | {"category": "league", "sport": "rescue"})
    league = Enquiry.objects.latest("pk")
    assert (league.category, league.sport) == (Enquiry.Category.LEAGUE, "rescue")

    spam = client.post(url, MESSAGE | {"website": "https://spam.example"})
    assert spam.status_code == 302
    assert Enquiry.objects.count() == 2

    person = make_applicant(tournament=public_tournament, email="ada@example.org")
    Client().post(url, MESSAGE)
    known = Enquiry.objects.latest("pk")
    assert known.person == person
    assert not known.unknown_sender
    page = _show(host_client, public_tournament, known)
    assert "A sender's address can be forged" in page.content.decode()

    # One epoch-aligned window for all six posts, also when the hour turns during the test.
    cache.clear()
    kept = Enquiry.objects.count()
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))
    answers = [client.post(url, MESSAGE).status_code for _ in range(6)]
    assert answers == [302] * 5 + [429]
    assert Enquiry.objects.count() == kept + 5


def _asked(tournament, message="Do I need a visa?"):
    """A signed-in volunteer who asked a question, on a client of their own."""
    asker = Client()
    asker.force_login(UserFactory())
    url = _url("volunteer_ask", tournament)
    asker.post(url, {"message": message})
    return asker, url, Enquiry.objects.latest("pk")


def test_a_volunteer_asks_and_reads_the_answers_but_never_a_staff_note(
    host, host_client, public_tournament, settings, monkeypatch
):
    """Someone who has not applied can ask; a question from a checklist step names the step (an
    unknown step is not kept); the asker reads the answer, not a staff note, and nobody else
    reads it; they read it also when its e-mail was refused by the server or dropped after the
    mailbox was withdrawn; a reply the form refuses is not kept."""
    client = Client()  # the volunteer; host_client is another client
    user = _signed_in(client)
    url = _url("volunteer_ask", public_tournament)
    client.post(url, {"message": "Do I need a visa?"})
    enquiry = Enquiry.objects.get()
    assert (enquiry.source, enquiry.asker, enquiry.person) == (Enquiry.Source.QUESTION, user, None)
    assert enquiry.from_email == user.email
    assert not enquiry.unknown_sender
    assert enquiry.messages.get().body == "Do I need a visa?"
    assert mail.outbox == []

    service.add_note(enquiry, host, "Internal: ask the embassy desk.")
    service.deliver_reply(service.queue_reply(enquiry, host, "No, not from the EU."))
    theirs = client.get(url).content.decode()
    assert "Do I need a visa?" in theirs
    assert "No, not from the EU." in theirs
    assert "embassy desk" not in theirs
    _signed_in(client, UserFactory())
    someone_else = client.get(url).content.decode()
    assert "Do I need a visa?" not in someone_else
    assert user.email not in someone_else

    person = make_applicant(tournament=public_tournament)
    for step, kept, subject in [
        ("tshirt", "tshirt", "Question about: T-shirt size"),
        ("no-such-step", "", "Which sizes are there?"),
    ]:
        _signed_in(client, person.user)
        client.post(url + f"?step={step}", {"message": "Which sizes are there?"})
        enquiry = Enquiry.objects.latest("pk")
        assert (enquiry.step, enquiry.subject, enquiry.person) == (kept, subject, person), step

    asker, url, enquiry = _asked(public_tournament)

    def refuse(*args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", refuse)
        reply = service.queue_reply(enquiry, host, "No, not from the EU.")
        assert not service.deliver_reply(reply)
    assert reply.outbound.status == OutboundEmail.Status.ERROR
    assert "No, not from the EU." in asker.get(url).content.decode()

    asker, url, enquiry = _asked(public_tournament)
    address = "help@example.org"
    settings.ENQUIRY_MAILBOXES = {
        address: {"host": "imap.example.org", "tournament_ids": [public_tournament.pk]}
    }
    EnquiryMailbox.objects.create(tournament=public_tournament, address=address)
    reply = service.queue_reply(enquiry, host, "No, not from the EU.")
    settings.ENQUIRY_MAILBOXES = {}  # the mailbox is withdrawn before the e-mail goes out
    assert not service.deliver_reply(reply)
    assert reply.outbound.status == OutboundEmail.Status.DROPPED
    assert "No, not from the EU." in asker.get(url).content.decode()

    asker, url, enquiry = _asked(public_tournament)
    detail = reverse(
        "tournament:mail_enquiry_detail",
        kwargs={"slug": public_tournament.slug, "pk": enquiry.pk},
    )
    refused = host_client.post(detail, {"action": "reply", "reply-body": "   "})
    assert refused.status_code == 200  # the form again, with its error; a send redirects
    assert not enquiry.messages.filter(kind=EnquiryMessage.Kind.REPLY).exists()
    assert "Answer from the organizers" not in asker.get(url).content.decode()
