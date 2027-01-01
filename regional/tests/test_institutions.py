"""Institutions and teams: who acts for an institution, how it is claimed, who confirms a
team, and the letter of intent."""

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.tests.factories import UserFactory
from regional import electorate, institutions
from regional.forms.institutions import SCAN_MAX_BYTES, ScanForm
from regional.forms.teams import TeamForm
from regional.models import Institution, InstitutionAdmin, Member, StandInTeam
from regional.tests.factories import (
    ElectionFactory,
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    StandInTeamFactory,
)

pytestmark = pytest.mark.django_db

ASKED, YES = InstitutionAdmin.State.ASKED, InstitutionAdmin.State.YES


def _asked(institution, user=None, message="I chair the club."):
    return InstitutionAdmin.objects.create(
        institution=institution, user=user or UserFactory(), state=ASKED, message=message
    )


def _person(institution, who):
    """An account that is ``who`` for ``institution`` and its region."""
    user = UserFactory(is_superuser=who == "site admin")
    if who == "second admin":
        institutions.add_admin(institution, user)
    elif who == "asked":
        _asked(institution, user)
    elif who == "admin of another institution":
        InstitutionFactory(region=institution.region, admin=user)
    elif who == "founder":
        MemberFactory(region=institution.region, user=user, founder=Member.Founder.YES)
    elif who == "mentor":
        StandInTeamFactory(institution=institution, mentor=user)
    return user


@pytest.mark.parametrize(
    ("who", "confirmed"),
    [
        ("first admin", True),
        ("second admin", True),
        ("asked", False),
        ("admin of another institution", False),
    ],
)
def test_each_admin_of_its_own_institution_confirms_a_team(client, who, confirmed):
    team = StandInTeamFactory(confirmed_at=None)
    first = institutions.admins_of(team.institution)[0]
    client.force_login(first if who == "first admin" else _person(team.institution, who))

    client.post(reverse("regional:team_confirm", args=[team.region.slug, team.pk]))

    team.refresh_from_db()
    assert bool(team.confirmed_at) is confirmed


def test_signing_a_letter_records_who_signed_and_when():
    institution = InstitutionFactory(letter_signed_at=None)
    admin = institutions.admins_of(institution)[0]

    institutions.sign_letter(institution, admin)

    institution.refresh_from_db()
    assert institution.letter_signed_by == admin
    assert institution.letter_signed_at is not None


@pytest.mark.parametrize(
    ("name", "content_type", "size", "valid"),
    [
        ("letter.pdf", "application/pdf", 10, True),
        ("letter.exe", "application/pdf", 10, False),
        ("letter.pdf", "text/html", 10, False),
        ("letter.png", "image/png", SCAN_MAX_BYTES + 1, False),
    ],
)
def test_a_scan_must_be_a_small_pdf_or_image(name, content_type, size, valid):
    scan = SimpleUploadedFile(name, b"x" * size, content_type=content_type)

    assert ScanForm({}, {"scan": scan}).is_valid() is valid


# ---- who acts for an institution ------------------------------------------------------------


def test_the_person_who_registers_an_institution_is_its_first_admin(client):
    member = MemberFactory()
    client.force_login(member.user)
    data = {"name": "Hill School", "kind": "school", "country": "AT", "website": ""}

    client.post(reverse("regional:institution_add", args=[member.region.slug]), data)

    school = Institution.objects.get(name="Hill School")
    assert institutions.admins_of(school) == [member.user]
    assert list(institutions.institutions_of(member.region, member.user)) == [school]


@pytest.mark.parametrize(
    ("who", "claimed", "status", "accepted"),
    [
        ("first admin", True, 302, True),
        ("site admin", True, 404, False),  # an institution with admins answers for itself
        ("site admin", False, 302, True),  # the claim of an institution nobody acts for
        ("founder", False, 404, False),
        ("asked", False, 404, False),
        ("nobody", False, 404, False),
    ],
)
def test_a_request_is_accepted_by_an_admin_or_by_a_site_admin_while_there_is_none(
    client, who, claimed, status, accepted
):
    school = InstitutionFactory() if claimed else InstitutionFactory(admin=None)
    request = _asked(school)
    decider = institutions.admins_of(school)[0] if who == "first admin" else _person(school, who)
    client.force_login(decider)
    url = reverse("regional:institution_request", args=[school.region.slug, school.pk, request.pk])

    response = client.post(url, {"action": "accept"})

    assert response.status_code == status
    assert institutions.acts_for(school, request.user) is accepted


def test_asking_twice_is_one_request_and_a_declined_person_can_ask_again():
    school = InstitutionFactory()
    admin, person = institutions.admins_of(school)[0], UserFactory()

    assert institutions.ask(school, person, "I teach there.")
    assert not institutions.ask(school, person, "Again.")
    assert not institutions.acts_for(school, person)
    request = institutions.requests_for(school).get()
    assert institutions.decide(school, request.pk, admin, accept=False)

    assert not institutions.decide(school, request.pk, admin, accept=True)
    assert institutions.ask(school, person, "I really do.")
    assert institutions.admins_of(school) == [admin]


@pytest.mark.parametrize(
    ("another_admin", "team_waiting", "letter", "removed"),
    [
        (True, True, True, True),
        (False, True, False, False),
        (False, False, True, False),
        (False, False, False, True),  # the institution is unclaimed again
    ],
)
def test_the_last_admin_stays_while_teams_wait_or_a_letter_is_in_force(
    another_admin, team_waiting, letter, removed
):
    school = InstitutionFactory(**({} if letter else {"letter_signed_at": None}))
    admin = institutions.admins_of(school)[0]
    if another_admin:
        institutions.add_admin(school, UserFactory())
    StandInTeamFactory(institution=school, confirmed_at=None if team_waiting else school.created_at)
    row = school.admin_rows.get(user=admin)

    bar = institutions.remove_admin(school, row.pk, admin)  # the admin steps down

    assert (bar == "") is removed
    assert institutions.acts_for(school, admin) is not removed


@pytest.mark.parametrize(
    ("who", "removes", "invites"),
    [
        ("second admin", True, True),
        ("site admin", True, False),
        ("founder", False, False),
        ("asked", False, False),
    ],
)
def test_only_admins_change_who_acts_for_a_claimed_institution(
    client, settings, who, removes, invites
):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
    school = InstitutionFactory(letter_signed_at=None)  # nothing holds its last admin
    first = school.admin_rows.get()
    client.force_login(_person(school, who))
    args = [school.region.slug, school.pk]

    invited = client.post(
        reverse("regional:institution_invite", args=args), {"email": "a@b.example"}
    )
    removed = client.post(reverse("regional:institution_admin_remove", args=[*args, first.pk]))

    assert (invited.status_code == 302, len(mail.outbox) == 1) == (invites, invites)
    assert removed.status_code == (302 if removes else 404)
    assert institutions.acts_for(school, first.user) is not removes


@pytest.mark.parametrize(
    ("who", "sees_admins", "sees_requests", "sees_teams"),
    [
        ("nobody", False, False, False),
        ("mentor", False, False, True),
        ("founder", True, False, True),
        ("second admin", True, True, True),
        ("site admin", True, False, True),
    ],
)
def test_the_page_of_an_institution_shows_its_people_only_to_those_they_concern(
    client, who, sees_admins, sees_requests, sees_teams
):
    school = InstitutionFactory()
    first = institutions.admins_of(school)[0]
    request = _asked(school, message="I run the robotics evenings.")
    client.force_login(_person(school, who))

    page = client.get(reverse("regional:institution", args=[school.region.slug, school.pk]))

    text = page.content.decode()
    assert (first.email in text) is sees_admins
    assert (request.user.email in text, request.message in text) == (sees_requests,) * 2
    assert ("teams" in page.context) is sees_teams


# ---- an institution nobody has claimed ------------------------------------------------------


def _team_form(region, **data):
    filled = {"name": "Amber Sparks", "league": "junior-soccer", **data}
    return TeamForm(filled, region=region)


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({}, "institution"),
        ({"institution": "listed", "new_institution": "Robotics Club"}, "new_institution"),
        ({"new_institution": "hill  SCHOOL"}, "new_institution"),  # listed already
        (
            {"new_institution": "Robotics Club", "new_institution_email": "nobody"},
            "new_institution_email",
        ),
    ],
)
def test_a_team_names_one_institution_listed_or_typed(data, field):
    region = RegionFactory()
    listed = InstitutionFactory(region=region, name="Hill School")
    if data.get("institution"):
        data = {**data, "institution": listed.pk}

    form = _team_form(region, **data)

    assert not form.is_valid()
    assert list(form.errors) == [field]


def test_a_typed_institution_is_unclaimed_and_its_team_waits_for_both_confirmations(
    client, admin_user
):
    member = MemberFactory()
    region = member.region
    client.force_login(member.user)
    data = {"name": "Amber Sparks", "league": "junior-soccer", "new_institution": "Robotics Club"}

    client.post(reverse("regional:team_add", args=[region.slug]), data)

    team = StandInTeam.objects.get(name="Amber Sparks")
    club = team.institution
    election = ElectionFactory(region=region)
    assert (club.added_by, institutions.admins_of(club)) == (member.user, [])
    assert not mail.outbox  # no address was given, so nobody is invited
    assert "claim Robotics Club" in institutions.vote_bar(team)
    # Claimed: the team still has no vote until a site admin has confirmed the institution
    # and the institution has confirmed the team.
    claimer = UserFactory()
    institutions.add_admin(club, claimer)
    assert "site admin has to confirm" in institutions.vote_bar(team)
    institutions.confirm_team(team, claimer)
    assert electorate.slots(election) == []
    institutions.confirm_institution(club, admin_user)
    team.refresh_from_db()
    assert institutions.vote_bar(team) == ""
    assert [slot.key for slot in electorate.slots(election)] == [f"team-{team.pk}"]
