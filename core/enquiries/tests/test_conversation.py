"""A volunteer's own questions on their application, beside what a decider asked them."""

import pytest
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry
from core.tests.factories import UserFactory, make_applicant

pytestmark = pytest.mark.django_db


def test_a_volunteers_question_is_read_and_answered_on_their_application(tournament, host_client):
    user = UserFactory(email="ada@example.org")
    person = make_applicant(tournament=tournament, user=user, first_name="Ada")
    enquiry = service.open_enquiry(
        tournament,
        source=Enquiry.Source.QUESTION,
        from_email=user.email,
        person=person,
        asker=user,
        body="Where do I park?",
    )
    service.add_note(enquiry, None, "Ask the venue first.")
    page = reverse("tournament:applications", kwargs={"slug": tournament.slug})

    def row():
        [found] = host_client.get(page).context["people"]
        return found

    before = row()
    assert (before.state[0], before.said_link) == ("Has a question", "Read and reply")
    # The staff's own note is not part of what was written to or by the volunteer.
    assert [line["body"] for line in before.conversation] == ["Where do I park?"]

    reply = {"action": "reply_resolve", "reply-body": "Behind the hall.", "next": page}
    url = reverse(
        "tournament:mail_enquiry_detail", kwargs={"slug": tournament.slug, "pk": enquiry.pk}
    )
    assert host_client.post(url, reply).url == page

    after = row()
    assert (after.state[0], after.open_enquiry) == ("To vet", None)
    assert [(line["theirs"], line["body"]) for line in after.conversation] == [
        (True, "Where do I park?"),
        (False, "Behind the hall."),
    ]
