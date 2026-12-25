"""Questions sent with "None / other": the site admins answer them or hand them to a tournament."""

import smtplib

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.archive import lock_tournament
from core.enquiries.models import Enquiry, EnquiryMessage
from core.tests.factories import TournamentFactory, UserFactory, make_applicant
from tests.audit_guard import unlogged_writes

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


def test_site_admins_hear_of_a_question(admin_client, admin_user):
    question = _ask()
    assert question.tournament is None
    (notice,) = mail.outbox
    assert notice.to == [admin_user.email]
    assert _url(question) in notice.body
    assert "become a volunteer" not in notice.body  # no way to send text through us

    page = admin_client.get(reverse(LIST)).content.decode()
    assert "How do I become a volunteer?" in page
    assert "Questions (1)" in page


def test_test_mode_sends_the_site_admins_no_notice(admin_user, settings):
    settings.MAIL_TEST_MODE = True
    assert _ask().awaits_staff
    assert mail.outbox == []


def test_an_account_that_asked_or_answered_can_be_deleted(admin_client, admin_user):
    asker = UserFactory()
    question = _ask(asker)
    answer = {"action": "reply", "reply-body": "Apply to a tournament near you."}
    answer["token"] = admin_client.get(_url(question)).context["token"]
    assert admin_client.post(_url(question), answer).status_code == 302
    with unlogged_writes("a question without a tournament writes no entries"):
        asker.delete()
        admin_user.delete()
    question.refresh_from_db()
    assert question.asker is None
    assert question.messages.count() == 2


def test_a_refused_notice_loses_neither_the_question_nor_the_other_notices(admin_user, monkeypatch):
    UserFactory(is_superuser=True)
    tried = []

    def refuse(backend, messages):
        tried.extend(messages)
        raise smtplib.SMTPException("delivery unavailable")

    monkeypatch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", refuse)
    assert _ask().awaits_staff
    assert len(tried) == 2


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


def test_test_mode_keeps_an_answer_and_delivers_nothing(admin_client, settings):
    question = _ask()
    mail.outbox.clear()
    settings.MAIL_TEST_MODE = True
    admin_client.post(_url(question), {"action": "reply", "reply-body": "Apply nearby."})
    question.refresh_from_db()
    assert question.is_done
    assert question.messages.filter(kind=EnquiryMessage.Kind.REPLY).exists()
    assert mail.outbox == []


@pytest.mark.parametrize(
    "command",
    [
        {"action": "reply", "reply-body": "My own answer."},
        {"action": "hand_over", "hand-note": "My own answer."},
        {"action": "delete"},
    ],
    ids=lambda command: command["action"],
)
def test_a_page_opened_before_an_answer_changes_nothing(admin_client, command):
    """The second admin reads who answered and keeps what they typed."""
    question = _ask()
    token = admin_client.get(_url(question)).context["token"]
    first = UserFactory(is_superuser=True, first_name="Grace", last_name="Hopper")
    colleague = Client()
    colleague.force_login(first)
    answer = {"action": "reply", "reply-body": "Apply nearby.", "token": token}
    assert colleague.post(_url(question), answer).status_code == 302
    mail.outbox.clear()

    data = command | {"token": token, "hand-tournament": TournamentFactory().pk}
    refused = admin_client.post(_url(question), data)
    assert refused.status_code == 409
    page = refused.content.decode()
    assert "Grace Hopper answered this question since you opened the page." in page
    assert "Open latest version in a new tab" in page
    assert ("My own answer." in page) == (command["action"] != "delete")
    assert mail.outbox == []
    question.refresh_from_db()
    assert question.tournament is None
    assert question.messages.count() == 2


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


def test_a_tournament_archived_meanwhile_takes_no_question(admin_client, monkeypatch):
    """The archive commits between the check of the form and the lock: the text stays in the form."""
    tournament = TournamentFactory(is_public=True)
    question = _ask()

    def archive_first(pk):
        tournament.is_archived = True
        tournament.save()
        return lock_tournament(pk)

    monkeypatch.setattr("core.enquiries.public_views.lock_tournament", archive_first)
    monkeypatch.setattr("core.enquiries.site.lock_tournament", archive_first)
    data = {"tournament": tournament.slug, "category": "general", "message": "Is there parking?"}
    data |= {"name": "Ada Lovelace", "email": "ada@example.org"}
    refused = Client().post(reverse("core:contact"), data)
    assert refused.status_code == 423
    assert "Is there parking?" in refused.content.decode()

    tournament.is_archived = False
    tournament.save()
    token = admin_client.get(_url(question)).context["token"]
    handed = {"action": "hand_over", "hand-tournament": tournament.pk, "token": token}
    assert admin_client.post(_url(question), handed).status_code == 423
    assert list(Enquiry.objects.values_list("pk", "tournament")) == [(question.pk, None)]


def test_a_site_admin_deletes_a_question_only_while_it_has_no_tournament(admin_client):
    question = _ask()
    admin_client.post(_url(question), {"action": "delete"})
    assert not Enquiry.objects.filter(pk=question.pk).exists()

    question = _ask()
    question.tournament = TournamentFactory()
    question.save()
    assert admin_client.post(_url(question), {"action": "delete"}).status_code == 302
    assert Enquiry.objects.filter(pk=question.pk).exists()
