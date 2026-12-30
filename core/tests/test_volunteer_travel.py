"""The volunteer form's questions about the days and the team someone travels with."""

import pytest
from django.urls import reverse

from core.forms.join import VolunteerForm
from core.people.models import Person
from core.tests.factories import PersonFactory, RoleFactory, make_applicant
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import sent, volunteer_url
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db


@pytest.fixture
def runner(public_tournament):
    return RoleFactory(tournament=public_tournament, name="Runner")


def _apply(client, tournament, *roles, **answers):
    return client.post(volunteer_url(tournament), sent(*roles, **answers))


def test_the_team_needs_a_name_only_while_the_box_is_ticked(
    client, volunteer, public_tournament, runner
):
    refused = _apply(client, public_tournament, runner, travelling_with_team="on", team_name=" ")
    assert refused.context["form"].errors["team_name"] == ["Enter the name of the team."]
    assert not Person.objects.exists()

    # A name typed before the box was unticked again is dropped, however long it is.
    response = _apply(client, public_tournament, runner, team_name="x" * 101)
    assert response.status_code == 302
    assert Person.objects.get().team_name == ""


def test_an_accepted_volunteer_can_clear_the_note_and_the_team(
    client, volunteer, public_tournament, runner
):
    person = PersonFactory(
        tournament=public_tournament,
        user=volunteer,
        email=volunteer.email,
        status=Person.Status.APPROVED,
        availability_note="Late on Friday",
        travelling_with_team=True,
        team_name="RoboOtters",
    )
    form = client.get(volunteer_url(public_tournament)).context["form"]
    assert form["availability_note"].value() == "Late on Friday"
    assert (form["travelling_with_team"].value(), form["team_name"].value()) == (True, "RoboOtters")

    assert _apply(client, public_tournament, runner).status_code == 302
    person.refresh_from_db()
    assert (person.availability_note, person.travelling_with_team, person.team_name) == (
        "",
        False,
        "",
    )


def test_organizers_read_the_note_and_the_team_with_the_application(public_tournament, host_client):
    person = make_applicant(
        tournament=public_tournament,
        availability_note="Late on Friday",
        travelling_with_team=True,
        team_name="RoboOtters",
    )
    kwargs = {"slug": public_tournament.slug}
    pages = (
        reverse("tournament:applications", kwargs=kwargs),
        reverse("tournament:person_edit", kwargs={**kwargs, "pk": person.pk}),
    )
    for url in pages:
        html = host_client.get(url).content.decode()
        assert "Late on Friday" in html and "RoboOtters" in html, url


@pytest.mark.parametrize("beds", [True, False])
def test_the_line_above_the_days_is_there_only_with_beds(public_tournament, beds):
    public_tournament.accommodation_enabled = beds
    public_tournament.tshirts_enabled = True
    assert bool(VolunteerForm(tournament=public_tournament).takes_longer) == beds


@pytest.mark.parametrize(
    ("switch", "question"),
    [
        ("accommodation_enabled", "accommodation_support"),
        ("visa_letters_offered", "visa_letter"),
        ("symposium_enabled", "symposium_attending"),
    ],
)
def test_the_form_asks_only_for_the_support_the_tournament_offers(
    public_tournament, switch, question
):
    assert question not in VolunteerForm(tournament=public_tournament).fields
    setattr(public_tournament, switch, True)
    assert question in VolunteerForm(tournament=public_tournament).fields


def test_an_accepted_volunteer_gives_the_travel_times_with_the_bed(public_tournament):
    """Where beds are offered; elsewhere the application keeps asking for them."""
    person = make_applicant(tournament=public_tournament, status="approved")
    for beds in (False, True):
        public_tournament.accommodation_enabled = beds
        fields = VolunteerForm(tournament=public_tournament, person=person).fields
        assert ("arrival_at" in fields) is not beds
