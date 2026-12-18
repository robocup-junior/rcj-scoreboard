"""The ``seen`` token a decide form posts (``core.people.approval.seen_state``): keyed, so a viewer
who may not read the referee answers learns nothing about them from it, and moved by every part of
the application a held re-send rewrites (a held re-send keeps when they applied), so a dialog
opened before it decides nothing (#686)."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink, RoleAssignment
from core.people.approval import seen_state
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person, PersonAvailability
from core.people.qualifications import YES, PersonQualification, Qualification
from core.tests.factories import LeagueFactory, RoleFactory, group_member, make_applicant
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory
from tests.helpers import decide_data, submitted

CHANGED = "changed while your page was open, so nothing was done"


@pytest.mark.django_db
def test_the_token_is_keyed_with_the_secret_key_and_the_person(tournament):
    """Peers and approver groups get it on the dashboard though they may not read the referee
    answers: two applications that sent the same get different tokens, and the token cannot be
    worked out without the secret key, so a guess of the answers cannot be checked against it."""
    sent = timezone.now()
    first, second = (
        make_applicant(
            tournament=tournament,
            first_name="Ada",
            last_name="Lovelace",
            applied_at=sent,
            referee_answers={"organizations": ["Robo Club"]},
        )
        for _ in range(2)
    )
    mode = tournament.approval_mode
    token = seen_state(first, mode)
    assert token != seen_state(second, mode)
    with override_settings(SECRET_KEY="another-secret-key-of-fifty-characters-or-more-123"):
        assert seen_state(first, mode) != token


def _name(tournament, person):
    person.last_name = "Byron"
    person.save(update_fields=["last_name"])


def _join_link(tournament, person):
    person.join_link = JoinLink.objects.create(
        tournament=tournament, label="Inspectors", code="INSP2345"
    )
    person.save(update_fields=["join_link"])


def _details(tournament, person):
    person.languages = "English, German"
    person.save(update_fields=["languages"])


def _days(tournament, person):
    starts_at = timezone.now().replace(microsecond=0)
    PersonAvailability.objects.create(
        person=person, starts_at=starts_at, ends_at=starts_at + datetime.timedelta(hours=3)
    )


def _qualifications(tournament, person):
    first_aid = Qualification.objects.create(
        tournament=tournament, name="First aid", kind=Qualification.Kind.YES_NO
    )
    PersonQualification.objects.create(person=person, qualification=first_aid, value=YES)


def _review_offers(tournament, person):
    document = DocumentFactory(league=LeagueFactory(tournament=tournament), requirement="off")
    ReviewOffer.objects.create(person=person, document=document, count=2)


#: What a held re-send rewrites besides the wishes, the note and the referee answers
#: (``core.people.applications.record_application``), one part at a time.
RESENT = {
    "name": _name,
    "join link": _join_link,
    "details": _details,
    "days": _days,
    "qualifications": _qualifications,
    "review offers": _review_offers,
}


@pytest.mark.django_db
@pytest.mark.parametrize("part", RESENT)
def test_a_confirm_dialog_from_before_a_held_re_send_does_nothing(part, tournament, host_client):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    helper = RoleFactory(tournament=tournament, name="Helper")
    member = Client()
    member.force_login(group_member(tournament, Side.INTERNATIONAL.value))
    person = make_applicant(tournament=tournament)
    url = reverse(
        "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    host_client.post(url, decide_data(person, "hold", roles_shown="1", roles=[helper.pk]))
    page = member.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    page = page.content.decode()
    assert "Confirm now" in page
    RESENT[part](tournament, person)

    response = member.post(url, submitted(page, url, "confirm"))
    said = " ".join(str(message) for message in get_messages(response.wsgi_request))
    assert CHANGED in said
    person.refresh_from_db()
    assert person.status == Person.Status.HELD
    assert not RoleAssignment.objects.filter(person=person).exists()
