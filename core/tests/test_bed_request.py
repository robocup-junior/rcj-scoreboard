"""The bed request and the travel times sent with the volunteer application."""

import datetime

import pytest
from django.urls import reverse

from core.models import JoinLink
from core.people.accommodation import offered_nights, open_requests, request_of
from core.people.accommodation_models import AccommodationBlock
from core.people.models import Person
from core.tests.factories import PersonFactory, RoleFactory
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import sent, volunteer_url
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    public_tournament.accommodation_enabled = True
    public_tournament.save(update_fields=["accommodation_enabled"])
    AccommodationBlock.objects.create(
        tournament=public_tournament, name="Everyone", beds=5, is_default=True
    )
    return public_tournament


@pytest.fixture
def runner(tour):
    return RoleFactory(tournament=tour, name="Runner")


@pytest.fixture
def nights(tour):
    return [night.key for night in offered_nights(tour)]


def _apply(client, tour, runner, **answers):
    return client.post(volunteer_url(tour), sent(runner, **answers))


def _page(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def test_a_bed_asked_with_the_application_waits_for_the_acceptance(
    client, volunteer, tour, runner, nights, host
):
    response = _apply(client, tour, runner, wants_bed="on", nights=nights[:1], bed_note="Quiet")
    assert response.status_code == 302
    person = Person.objects.get()
    bed = request_of(person)
    assert (person.status, bed.nights, bed.note) == (Person.Status.APPLIED, nights[:1], "Quiet")

    # The organizers read it with the application, but cannot confirm it yet.
    host_client = signed_in(host)
    assert (
        "<dt>Asks for a bed</dt>" in host_client.get(_page(tour, "applications")).content.decode()
    )
    assert not open_requests(tour).exists()
    confirm = _page(tour, "accommodation_confirm", pk=person.pk)
    assert host_client.get(confirm).status_code == 302
    form = client.get(volunteer_url(tour)).context["form"]
    assert (form["wants_bed"].value(), form["nights"].value()) == (True, nights[:1])

    person.status = Person.Status.APPROVED
    person.save(update_fields=["status"])
    assert open_requests(tour).get() == bed
    assert host_client.get(confirm).status_code == 200

    # The form no longer changes the bed of someone accepted.
    assert _apply(client, tour, runner).status_code == 302
    assert request_of(person) == bed


def test_the_bed_needs_a_night_and_goes_when_the_box_or_the_team_says_so(
    client, volunteer, tour, runner, nights
):
    refused = _apply(client, tour, runner, wants_bed="on")
    assert refused.context["form"].errors["nights"] == ["Tick the nights you need a bed."]
    refused = _apply(client, tour, runner, wants_bed="on", nights=["1999-01-01"])
    assert "nights" in refused.context["form"].errors
    assert not Person.objects.exists()

    team = {"travelling_with_team": "on", "team_name": "RoboOtters"}
    bed = {"wants_bed": "on", "nights": nights}
    for answers, stays, kept in (
        ({**team, "staying_with_team": "yes", **bed}, True, False),
        ({**team, "staying_with_team": "no", **bed}, False, True),
        ({**team, **bed}, None, True),
        ({"staying_with_team": "yes", **bed}, None, True),  # no team: the answer is dropped
        ({"nights": nights}, None, False),  # the box unticked again
    ):
        assert _apply(client, tour, runner, **answers).status_code == 302
        person = Person.objects.get()
        assert (person.staying_with_team, request_of(person) is not None) == (stays, kept), answers
        person.delete()


def test_an_accepted_volunteer_on_a_join_link_is_sent_to_their_own_page(volunteer, tour, runner):
    PersonFactory(tournament=tour, user=volunteer, status=Person.Status.APPROVED)
    link = JoinLink.objects.create(tournament=tour, label="Runners", code="RUNNERS2")

    page = signed_in(volunteer).get(reverse("core:join_code", args=[link.code]))

    assert page.status_code == 200
    assert f'{volunteer_url(tour)}#accommodation"' in page.content.decode()


def test_every_night_is_offered_and_those_between_help_days_are_ticked(
    client, volunteer, tour, runner, nights
):
    html = client.get(volunteer_url(tour)).content.decode()
    for night in nights:
        assert f'name="nights" value="{night}"' in html
    assert "disabled" not in html.split("data-bed-details")[1].split("</section>")[0]


def test_the_times_are_asked_of_everyone_and_not_known_is_an_answer(
    client, volunteer, public_tournament, host
):
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    page = client.get(volunteer_url(public_tournament)).context["form"]
    assert "wants_bed" not in page.fields  # no beds here, the times are still asked
    assert (page["arrival_unknown"].value(), page["departure_unknown"].value()) == (True, True)

    refused = _apply(
        client,
        public_tournament,
        runner,
        arrival_at="2027-04-09T10:00",
        departure_at="2027-04-08T10:00",
    )
    assert "departure_at" in refused.context["form"].errors

    # A time given wins over the box left ticked.
    answers = {"arrival_at": "2027-04-09T10:00", "arrival_unknown": "on", "departure_unknown": "on"}
    assert _apply(client, public_tournament, runner, **answers).status_code == 302
    person = Person.objects.get()
    assert person.arrival_at is not None and person.departure_at is None
    assert (person.arrival_unknown, person.departure_unknown) == (False, True)
    form = signed_in(host).get(_page(public_tournament, "person_edit", pk=person.pk))
    assert "Departure not known yet." in form.content.decode()


def test_the_organizers_find_who_does_not_know_the_journey_yet(public_tournament, host_client):
    at = datetime.datetime(2027, 4, 8, 12, tzinfo=datetime.UTC)
    applied = {"tournament": public_tournament, "status": Person.Status.APPLIED}
    neither = PersonFactory(**applied, arrival_unknown=True, departure_unknown=True)
    leaves = PersonFactory(**applied, arrival_at=at, departure_unknown=True)
    PersonFactory(**applied)  # never asked

    def found(**query):
        page = host_client.get(_page(public_tournament, "applications"), query)
        return {person.pk for person in page.context["people"]}

    assert found(travel="arrival_unknown") == {neither.pk}
    assert found(travel="departure_unknown") == {neither.pk, leaves.pk}
    assert found(travel=["arrival_unknown", "departure_unknown"]) == {neither.pk, leaves.pk}
