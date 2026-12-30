"""The travel times sent with the volunteer application, and where a volunteer already accepted
asks for a bed."""

import datetime

import pytest
from django.urls import reverse

from core.models import JoinLink
from core.people.accommodation import save_request
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.models import Person
from core.tests.factories import PersonFactory, RoleFactory, make_applicant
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


def _apply(client, tour, runner, **answers):
    return client.post(volunteer_url(tour), sent(runner, **answers))


def _page(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def test_an_accepted_volunteer_on_a_join_link_is_sent_to_their_own_page(volunteer, tour, runner):
    PersonFactory(tournament=tour, user=volunteer, status=Person.Status.APPROVED)
    link = JoinLink.objects.create(tournament=tour, label="Runners", code="RUNNERS2")

    page = signed_in(volunteer).get(reverse("core:join_code", args=[link.code]))

    assert page.status_code == 200
    assert f'{volunteer_url(tour)}#accommodation"' in page.content.decode()


def test_the_times_are_asked_of_everyone_and_not_known_is_an_answer(
    client, volunteer, public_tournament, host
):
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    page = client.get(volunteer_url(public_tournament)).context["form"]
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


def test_unticking_the_support_while_waiting_withdraws_the_bed_asked_for_before(
    client, volunteer, tour, runner
):
    """An application of an earlier release asked for the nights at once."""
    person = make_applicant(tournament=tour, user=volunteer, accommodation_support=True)
    save_request(person, nights=["2027-04-08"], note="")
    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    for ticked, beds in (({"accommodation_support": "on"}, 1), ({}, 0)):
        assert _apply(client, tour, runner, token=token, **ticked).status_code == 302
        assert AccommodationRequest.objects.filter(person=person).count() == beds
        token = client.get(volunteer_url(tour)).context["form"]["token"].value()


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
