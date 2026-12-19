"""The e-mail about a changed privacy notice, sent by an organizer (#692)."""

import pytest
from django.urls import reverse

from core.mail.models import OutboundEmail
from core.people.consent import current_notice, record_answers, save_notice
from core.people.notice_mail import notice_mail_recipients
from core.tests.factories import PersonFactory, make_applicant

pytestmark = pytest.mark.django_db


def _url(tournament, name):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def _confirmed(tournament, **fields):
    person = make_applicant(tournament=tournament, **fields)
    record_answers(person, notice=current_notice(tournament))
    return person


def test_only_volunteers_on_an_older_text_get_it_once_and_only_when_sent(
    host_client, public_tournament
):
    save_notice(public_tournament, "Old words.", by=None)
    old = _confirmed(public_tournament, first_name="Ada")
    nowhere = PersonFactory(tournament=public_tournament, email="", user=None)
    record_answers(nowhere, notice=current_notice(public_tournament))
    host_client.post(_url(public_tournament, "applications_notice"), {"body": "New words."})
    current = _confirmed(public_tournament)
    assert not OutboundEmail.objects.exists()

    page = host_client.get(_url(public_tournament, "applications_settings"))
    assert page.context["notice_mail_count"] == 1
    assert "E-mail 1 volunteer" in page.content.decode()

    for _ in range(2):
        host_client.post(_url(public_tournament, "applications_notice_mail"))
    mail = OutboundEmail.objects.get()
    assert mail.to_email == old.email != current.email
    assert mail.subject == f"The privacy notice of {public_tournament.name} changed"
    assert "Hi Ada" in mail.html_body
    assert _url(public_tournament, "volunteer_data") in mail.html_body
    assert (
        host_client.get(_url(public_tournament, "applications_settings")).context[
            "notice_mail_count"
        ]
        == 0
    )


def test_the_same_words_saved_again_need_no_mail(public_tournament):
    save_notice(public_tournament, "Our words.", by=None)
    _confirmed(public_tournament)
    save_notice(public_tournament, "", by=None)
    save_notice(public_tournament, "Our words.", by=None)
    assert notice_mail_recipients(public_tournament) == []
