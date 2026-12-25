"""The e-mail about a changed privacy notice, sent by an organizer (#692)."""

import pytest

from core.mail.models import OutboundEmail
from core.people.consent import current_notice, record_answers, save_notice
from core.people.notice_mail import notice_mail_recipients
from core.tests.factories import PersonFactory
from core.tests.volunteer_form_helpers import confirmed
from tests.helpers import url

pytestmark = pytest.mark.django_db


def test_only_volunteers_on_an_older_text_get_it_once_and_only_when_sent(
    host_client, public_tournament
):
    save_notice(public_tournament, "Old words.", by=None)
    old = confirmed(public_tournament, first_name="Ada")
    nowhere = PersonFactory(tournament=public_tournament, email="", user=None)
    record_answers(nowhere, notice=current_notice(public_tournament))
    host_client.post(url("applications_notice", public_tournament), {"body": "New words."})
    current = confirmed(public_tournament)
    assert not OutboundEmail.objects.exists()

    page = host_client.get(url("applications_settings", public_tournament))
    assert page.context["notice_mail_count"] == 1
    assert "E-mail 1 volunteer" in page.content.decode()

    for _ in range(2):
        host_client.post(url("applications_notice_mail", public_tournament))
    mail = OutboundEmail.objects.get()
    assert mail.to_email == old.email != current.email
    assert mail.subject == f"The privacy notice of {public_tournament.name} changed"
    assert "Hi Ada" in mail.html_body
    assert url("volunteer_data", public_tournament) in mail.html_body
    assert (
        host_client.get(url("applications_settings", public_tournament)).context[
            "notice_mail_count"
        ]
        == 0
    )


def test_the_same_words_saved_again_need_no_mail(public_tournament):
    save_notice(public_tournament, "Our words.", by=None)
    confirmed(public_tournament)
    save_notice(public_tournament, "", by=None)
    save_notice(public_tournament, "Our words.", by=None)
    assert notice_mail_recipients(public_tournament) == []
