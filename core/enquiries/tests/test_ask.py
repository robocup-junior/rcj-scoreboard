"""Asking: the public contact form and a signed-in volunteer's question."""

import time
import types

import django_ratelimit.core
import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry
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


def test_the_contact_form_opens_an_enquiry_and_sends_no_email(client, public_tournament):
    response = client.post(_url("contact", public_tournament), MESSAGE, follow=True)

    enquiry = Enquiry.objects.get()
    assert (enquiry.tournament, enquiry.source) == (public_tournament, Enquiry.Source.FORM)
    assert (enquiry.from_name, enquiry.from_email) == ("Ada Lovelace", "ada@example.org")
    assert (enquiry.subject, enquiry.category) == ("Parking", Enquiry.Category.GENERAL)
    assert enquiry.unknown_sender
    assert enquiry.awaits_staff
    assert enquiry.messages.get().body == "Where do I park?"
    assert "Sent. We answer by e-mail." in response.content.decode()
    assert mail.outbox == []


def test_a_message_about_a_league_names_the_league(client, public_tournament):
    url = _url("contact", public_tournament)

    refused = client.post(url, MESSAGE | {"category": "league"})

    assert "Choose the league." in refused.content.decode()
    assert not Enquiry.objects.exists()

    client.post(url, MESSAGE | {"category": "league", "sport": "rescue"})

    enquiry = Enquiry.objects.get()
    assert (enquiry.category, enquiry.sport) == (Enquiry.Category.LEAGUE, "rescue")


def test_a_program_that_fills_the_hidden_field_is_told_sent_and_nothing_is_kept(
    client, public_tournament
):
    response = client.post(
        _url("contact", public_tournament), MESSAGE | {"website": "https://spam.example"}
    )

    assert response.status_code == 302
    assert not Enquiry.objects.exists()


def test_the_contact_form_takes_five_messages_an_hour_from_one_address(
    client, public_tournament, monkeypatch
):
    # One epoch-aligned window for all six posts, also when the hour turns during the test.
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))
    url = _url("contact", public_tournament)

    answers = [client.post(url, MESSAGE).status_code for _ in range(6)]

    assert answers == [302] * 5 + [429]
    assert Enquiry.objects.count() == 5


def test_a_typed_address_of_a_volunteer_is_shown_as_theirs_and_as_unproven(
    host_client, public_tournament
):
    from django.test import Client

    person = make_applicant(tournament=public_tournament, email="ada@example.org")

    Client().post(_url("contact", public_tournament), MESSAGE)

    enquiry = Enquiry.objects.get()
    assert enquiry.person == person
    assert not enquiry.unknown_sender
    page = host_client.get(
        reverse(
            "tournament:mail_enquiry_detail",
            kwargs={"slug": public_tournament.slug, "pk": enquiry.pk},
        )
    )
    assert "A sender's address can be forged" in page.content.decode()


def test_someone_who_has_not_applied_can_ask(client, public_tournament):
    user = _signed_in(client)

    client.post(_url("volunteer_ask", public_tournament), {"message": "Do I need a visa?"})

    enquiry = Enquiry.objects.get()
    assert (enquiry.source, enquiry.asker, enquiry.person) == (
        Enquiry.Source.QUESTION,
        user,
        None,
    )
    assert enquiry.from_email == user.email
    assert not enquiry.unknown_sender
    assert enquiry.messages.get().body == "Do I need a visa?"
    assert mail.outbox == []


@pytest.mark.parametrize(
    ("step", "kept", "subject"),
    [
        ("tshirt", "tshirt", "Question about: T-shirt size"),
        ("no-such-step", "", "Which sizes are there?"),
    ],
)
def test_a_question_from_a_checklist_step_names_the_step(
    client, public_tournament, step, kept, subject
):
    person = make_applicant(tournament=public_tournament)
    _signed_in(client, person.user)

    client.post(
        _url("volunteer_ask", public_tournament) + f"?step={step}",
        {"message": "Which sizes are there?"},
    )

    enquiry = Enquiry.objects.get()
    assert (enquiry.step, enquiry.subject, enquiry.person) == (kept, subject, person)


def test_the_asker_reads_the_answer_but_never_a_staff_note(client, host, public_tournament):
    user = _signed_in(client)
    url = _url("volunteer_ask", public_tournament)
    client.post(url, {"message": "Do I need a visa?"})
    enquiry = Enquiry.objects.get()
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
