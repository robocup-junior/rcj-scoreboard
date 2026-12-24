"""Questions sent with "None / other": the site admins answer them or hand them to a tournament."""

import smtplib

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.enquiries.models import Enquiry, EnquiryMessage
from core.tests.factories import TournamentFactory, UserFactory, make_applicant

pytestmark = pytest.mark.django_db

LIST = "core:question_list"


@pytest.fixture(autouse=True)
def _fresh_budget():
    cache.clear()
    yield
    cache.clear()


def _ask(user=None, message="How do I become a volunteer?"):
    client = Client()
    data = {"tournament": "", "category": "general", "message": message}
    if user:
        client.force_login(user)
    else:
        data |= {"name": "Ada Lovelace", "email": "ada@example.org"}
    assert client.post(reverse("core:contact"), data).status_code == 302
    return Enquiry.objects.latest("pk")


def _url(question):
    return reverse("core:question_detail", kwargs={"pk": question.pk})


def test_site_admins_hear_of_a_question_and_nobody_else_reads_it(admin_client, admin_user, host):
    question = _ask()
    assert question.tournament is None
    (notice,) = mail.outbox
    assert notice.to == [admin_user.email]
    assert _url(question) in notice.body
    assert "become a volunteer" not in notice.body  # no way to send text through us

    page = admin_client.get(reverse(LIST)).content.decode()
    assert "How do I become a volunteer?" in page
    assert "Questions (1)" in page

    organizer = Client()
    organizer.force_login(host)
    for url in (reverse(LIST), _url(question)):
        assert organizer.get(url).status_code == 403
        assert organizer.post(url, {"action": "delete"}).status_code in (403, 405)
    assert Enquiry.objects.filter(pk=question.pk).exists()


def test_a_mail_outage_does_not_lose_the_question(admin_user, monkeypatch):
    def refuse(*args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    monkeypatch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", refuse)
    assert _ask().awaits_staff


def test_a_site_admin_answers_by_e_mail(admin_client, admin_user, monkeypatch):
    """A refused e-mail keeps the text in the form and the question open; a sent one marks it
    done, and the asker reads it on the contact page."""
    asker = UserFactory()
    question = _ask(asker)
    mail.outbox.clear()
    answer = {"action": "reply", "reply-body": "Apply to a tournament near you."}

    def refuse(*args, **kwargs):
        raise smtplib.SMTPException("delivery unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", refuse)
        page = admin_client.post(_url(question), answer).content.decode()
    assert "The e-mail could not be sent." in page
    assert "Apply to a tournament near you." in page
    question.refresh_from_db()
    assert question.awaits_staff
    assert not question.messages.filter(kind=EnquiryMessage.Kind.REPLY).exists()

    assert admin_client.post(_url(question), answer).status_code == 302
    (sent,) = mail.outbox
    assert sent.to == [asker.email]
    assert "Apply to a tournament near you." in sent.body
    assert reverse("core:contact") in sent.body
    question.refresh_from_db()
    assert (question.awaits_staff, question.is_done) == (False, True)

    client = Client()
    client.force_login(asker)
    assert "Apply to a tournament near you." in client.get(reverse("core:contact")).content.decode()


def test_a_handed_over_question_belongs_to_the_tournament(admin_client):
    """It becomes an enquiry there with the asker's volunteer record and a staff note the asker
    does not see, and leaves the site admins' pages. An archived tournament cannot take it."""
    tournament = TournamentFactory(is_public=True)
    archived = TournamentFactory(is_archived=True)
    person = make_applicant(tournament=tournament)
    question = _ask(person.user, "Where is the hotel?")
    mail.outbox.clear()

    data = {"action": "hand_over", "hand-note": "They mean Hall 2."}
    refused = admin_client.post(_url(question), data | {"hand-tournament": archived.pk})
    assert refused.status_code == 200
    question.refresh_from_db()
    assert question.tournament is None

    assert (
        admin_client.post(_url(question), data | {"hand-tournament": tournament.pk}).status_code
        == 302
    )
    question.refresh_from_db()
    assert (question.tournament, question.person) == (tournament, person)
    assert question.awaits_staff
    note = question.messages.get(kind=EnquiryMessage.Kind.NOTE)
    assert "They mean Hall 2." in note.body
    assert mail.outbox == []
    assert admin_client.get(_url(question)).status_code == 404
    assert "Where is the hotel?" not in admin_client.get(reverse(LIST)).content.decode()

    client = Client()
    client.force_login(person.user)
    theirs = client.get(reverse("core:contact")).content.decode()
    assert "Where is the hotel?" in theirs
    assert "They mean Hall 2." not in theirs

    unknown = _ask()
    admin_client.post(_url(unknown), {"action": "hand_over", "hand-tournament": tournament.pk})
    unknown.refresh_from_db()
    assert unknown.unknown_sender


def test_a_site_admin_deletes_a_question_only_while_it_has_no_tournament(admin_client):
    question = _ask()
    admin_client.post(_url(question), {"action": "delete"})
    assert not Enquiry.objects.filter(pk=question.pk).exists()

    question = _ask()
    question.tournament = TournamentFactory()
    question.save()
    assert admin_client.post(_url(question), {"action": "delete"}).status_code == 302
    assert Enquiry.objects.filter(pk=question.pk).exists()
