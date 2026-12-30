"""The travel times sent with the volunteer application."""

import datetime

import pytest
from django.urls import reverse

from core.people.accommodation_models import AccommodationRequest
from core.people.models import Person
from core.tests.factories import PersonFactory, RoleFactory, make_applicant
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import sent, volunteer_url
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db


def _apply(client, tour, runner, **answers):
    return client.post(volunteer_url(tour), sent(runner, **answers))


def _page(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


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
    client, volunteer, public_tournament
):
    """An application of an earlier release asked for the nights at once."""
    tour = public_tournament
    tour.accommodation_enabled = True
    tour.save()
    runner = RoleFactory(tournament=tour, name="Runner")
    person = make_applicant(tournament=tour, user=volunteer, accommodation_support=True)
    AccommodationRequest.objects.create(person=person, answer="needed", nights=["2027-04-08"])
    for ticked, beds in (({"accommodation_support": "on"}, 1), ({}, 0)):
        token = client.get(volunteer_url(tour)).context["form"]["token"].value()
        assert _apply(client, tour, runner, token=token, **ticked).status_code == 302
        assert AccommodationRequest.objects.filter(person=person).count() == beds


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
