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
from core.people.accommodation_models import AccommodationRequest
from core.people.approval import seen_state
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person, PersonAvailability
from core.people.qualifications import YES, PersonQualification, Qualification
from core.people.retract import request_retraction
from core.tests.factories import LeagueFactory, RoleFactory, group_member, make_applicant
from core.tests.person_page_helpers import opened_page, person_url
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory
from tests.helpers import decide_data, submitted

CHANGED = "changed while your page was open, so nothing was done"


@pytest.mark.sweep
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
    person.languages = "de, en"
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


def _bed(tournament, person):
    AccommodationRequest.objects.create(person=person, nights=["2027-04-08"])


#: What a held re-send rewrites besides the wishes, the note and the referee answers
#: (``core.people.applications.record_application``), one part at a time.
RESENT = {
    "name": _name,
    "join link": _join_link,
    "details": _details,
    "days": _days,
    "qualifications": _qualifications,
    "review offers": _review_offers,
    "bed": _bed,
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "part",
    [
        pytest.param(part, marks=() if part in ("name", "days") else pytest.mark.sweep)
        for part in RESENT
    ],
)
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


def _decide_url(person):
    return reverse(
        "tournament:application_decide", kwargs={"slug": person.tournament.slug, "pk": person.pk}
    )


def _said(response):
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


@pytest.mark.sweep
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("decision", "status"),
    [
        ("approve", Person.Status.APPROVED),
        pytest.param("decline", Person.Status.DECLINED, marks=pytest.mark.sweep),  # same path
    ],
)
def test_a_person_page_shown_again_after_a_failed_save_still_decides(
    tournament, host_client, decision, status
):
    """The page shown again carries the posted fields in its form; its decide forms show the
    application as stored, which nothing changed."""
    person = make_applicant(tournament=tournament, last_name="Byron", languages="en")
    page = opened_page(host_client, tournament, person, last_name="Lovelace", languages=["de"])
    again = host_client.post(person_url(tournament, person), {**page, "first_name": ""})
    assert again.context["form"].errors
    url = _decide_url(person)

    response = host_client.post(url, submitted(again.content.decode(), url, decision))
    assert CHANGED not in _said(response), decision
    person.refresh_from_db()
    assert (person.status, person.last_name) == (status, "Byron"), decision


#: The roles of the join link the applicant came through before an organizer gives it a Rescue
#: role instead: the acceptance reads the link's sports (``JoinLink.join_disciplines``, a link
#: with no roles its ``seed_discipline``) and the person page shows its roles ("Asked for").
LINK_ROLES = {"roles swapped": [("Inspector", "soccer")], "first role on a link with none": []}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "before",
    [
        pytest.param(before, marks=() if before == "roles swapped" else pytest.mark.sweep)
        for before in LINK_ROLES
    ],
)
def test_an_accept_dialog_from_before_its_join_link_was_edited_does_nothing(
    before, tournament, host_client
):
    link = JoinLink.objects.create(
        tournament=tournament, label="Soccer", code="SOCC2345", seed_discipline="soccer"
    )
    roles = [RoleFactory(tournament=tournament, name=n, sport=s) for n, s in LINK_ROLES[before]]
    link.roles.set(roles)
    person = make_applicant(tournament=tournament, join_link=link)
    page = host_client.get(person_url(tournament, person)).content.decode()
    link.roles.set([RoleFactory(tournament=tournament, name="Runner", sport="rescue")])
    url = _decide_url(person)

    response = host_client.post(url, submitted(page, url, "approve"))
    assert CHANGED in _said(response)
    person.refresh_from_db()
    assert person.status == Person.Status.APPLIED


@pytest.mark.sweep
@pytest.mark.django_db
@pytest.mark.parametrize(
    "decision",
    ["approve", pytest.param("decline", marks=pytest.mark.sweep)],  # same path
)
def test_a_decision_from_before_the_applicant_asked_to_retract_does_nothing(
    tournament, host_client, decision
):
    person = make_applicant(tournament=tournament)
    page = host_client.get(person_url(tournament, person)).content.decode()
    request_retraction(person, "I cannot come after all")
    url = _decide_url(person)

    response = host_client.post(url, submitted(page, url, decision))
    assert CHANGED in _said(response), decision
    person.refresh_from_db()
    assert person.status == Person.Status.APPLIED
    assert person.retraction_reason == "I cannot come after all"
