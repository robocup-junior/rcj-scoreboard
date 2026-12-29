"""Asking on the contact page, signed out and signed in."""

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
from core.enquiries.forms import NO_TOURNAMENT
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage
from core.mail.models import OutboundEmail
from core.tests.factories import TournamentFactory, UserFactory, make_applicant
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db

MESSAGE = {
    "name": "Ada Lovelace",
    "email": "ada@example.org",
    "category": "general",
    "message": "Where do I park?",
    "website": "",
}
#: What someone signed in sends.
QUESTION = {"category": "general", "message": "Do I need a visa?"}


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


def _contact(tournament=None, step=""):
    query = f"?tournament={tournament.slug}" if tournament else ""
    return reverse("core:contact") + query + (f"&step={step}" if step else "")


def test_the_contact_page_opens_an_enquiry_for_staff(host_client, public_tournament, monkeypatch):
    """Signed out: opens an enquiry and sends no e-mail; a program filling the hidden field is
    told "sent" and nothing is kept; a typed address of a volunteer is shown as theirs and as
    unproven, and does not choose the league; five messages an hour from one address."""
    client = Client()  # signed out; host_client is another client
    message = MESSAGE | {"tournament": public_tournament.slug}
    url = _contact(public_tournament)
    response = client.post(url, message, follow=True)

    enquiry = Enquiry.objects.get()
    assert (enquiry.tournament, enquiry.source) == (public_tournament, Enquiry.Source.FORM)
    assert (enquiry.from_name, enquiry.from_email) == ("Ada Lovelace", "ada@example.org")
    assert (enquiry.subject, enquiry.category) == ("Where do I park?", Enquiry.Category.GENERAL)
    assert enquiry.unknown_sender
    assert enquiry.awaits_staff
    assert enquiry.messages.get().body == "Where do I park?"
    assert "Sent. The answer comes by e-mail to ada@example.org." in response.content.decode()
    assert mail.outbox == []

    spam = client.post(url, message | {"website": "https://spam.example"})
    assert spam.status_code == 302
    assert Enquiry.objects.count() == 1
    refused = client.post(url, message | {"category": "league"})
    assert refused.status_code == 200  # staff sort under a league, senders cannot
    assert Enquiry.objects.count() == 1

    person = make_applicant(tournament=public_tournament, email="ada@example.org")
    RefereeFactory(tournament=public_tournament, person=person)
    client.post(url, message | {"category": "visa"})
    known = Enquiry.objects.latest("pk")
    assert (known.person, known.category) == (person, Enquiry.Category.VISA)
    assert not known.unknown_sender
    client.post(url, message)
    assert Enquiry.objects.latest("pk").category == Enquiry.Category.GENERAL
    page = _show(host_client, public_tournament, known)
    assert "A sender's address can be forged" in page.content.decode()

    # One epoch-aligned window for all six posts, also when the hour turns during the test.
    cache.clear()
    kept = Enquiry.objects.count()
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))
    answers = [client.post(url, message).status_code for _ in range(6)]
    assert answers == [302] * 5 + [429]
    assert Enquiry.objects.count() == kept + 5


def test_the_contact_page_names_only_tournaments_the_sender_may_write_to(public_tournament):
    """A link preselects a public tournament. A private one answers like one that does not exist,
    also when posted, except to someone who applied there. An archived one takes no questions."""
    private = TournamentFactory(is_public=False, name="Secret Cup")
    archived = TournamentFactory(is_public=True, is_archived=True, name="Old Cup")
    client = Client()

    def chosen(tournament):
        return client.get(_contact(tournament)).context["form"]["tournament"].value()

    assert chosen(public_tournament) == public_tournament.slug
    assert chosen(None) == NO_TOURNAMENT
    page = client.get(_contact(private))
    assert page.status_code == 200
    assert "Secret Cup" not in page.content.decode()
    assert "checked" not in str(page.context["form"]["tournament"])
    assert "Old Cup is archived and takes no more questions." in (
        client.get(_contact(archived)).content.decode()
    )
    for slug in (private.slug, archived.slug, "no-such-slug"):
        refused = client.post(reverse("core:contact"), MESSAGE | {"tournament": slug})
        assert refused.status_code == 200, slug
        assert "Secret Cup" not in refused.content.decode()
    # Sending again without a new choice is no "None / other", however often.
    for data in (MESSAGE, MESSAGE | {"tournament": ""}):
        refused = client.post(reverse("core:contact"), data)
        assert refused.context["form"].has_error("tournament", "required")
        assert "checked" not in str(refused.context["form"]["tournament"])
        assert "Where do I park?" in refused.content.decode()
    assert not Enquiry.objects.exists()

    person = make_applicant(tournament=private, status="declined")
    _signed_in(client, person.user)
    assert chosen(private) == private.slug
    client.post(_contact(private), {**QUESTION, "tournament": private.slug})
    assert Enquiry.objects.get().person == person


def test_the_old_addresses_lead_to_the_contact_page(public_tournament):
    """Links in e-mails already sent keep working, with their step."""
    client = Client()
    assert client.get(_url("contact", public_tournament)).url == _contact(public_tournament)
    _signed_in(client)
    old = _url("volunteer_ask", public_tournament) + "?step=cvent"
    page = client.get(old, follow=True)
    assert page.redirect_chain == [(_contact(public_tournament, "cvent"), 302)]
    assert page.context["form"]["category"].value() == Enquiry.Category.REGISTRATION


def test_a_question_by_someone_with_roles_in_one_league_is_filed_there(public_tournament):
    person = make_applicant(tournament=public_tournament)
    RefereeFactory(tournament=public_tournament, person=person)
    client = Client()
    _signed_in(client, person.user)
    for category, filed in (("general", ("league", "soccer")), ("visa", ("visa", ""))):
        client.post(
            _contact(public_tournament),
            QUESTION | {"tournament": public_tournament.slug, "category": category},
        )
        enquiry = Enquiry.objects.latest("pk")
        assert (enquiry.category, enquiry.sport) == filed


def _asked(tournament, message="Do I need a visa?"):
    """A signed-in volunteer who asked a question, on a client of their own."""
    asker = Client()
    asker.force_login(UserFactory())
    url = _contact(tournament)
    asker.post(url, QUESTION | {"tournament": tournament.slug, "message": message})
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
    url = _contact(public_tournament)
    client.post(url, QUESTION | {"tournament": public_tournament.slug})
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
        client.post(
            f"{url}&step={step}",
            QUESTION | {"tournament": public_tournament.slug, "message": "Which sizes are there?"},
        )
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
