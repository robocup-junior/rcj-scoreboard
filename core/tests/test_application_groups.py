"""The applications list in groups by the league of the first wish, and the tournament's T-shirt
switch on the volunteer form."""

import pytest
from django.test import Client
from django.urls import reverse

from core.people.models import Person
from core.tests.factories import RoleFactory
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from tests.helpers import make_caller, shown_rules

pytestmark = pytest.mark.django_db


def _switch_off(client, tournament):
    url = reverse("tournament:applications_rules", kwargs={"slug": tournament.slug})
    settings = reverse("tournament:applications_settings", kwargs={"slug": tournament.slug})
    data = shown_rules(client.get(settings))
    del data["tshirts_enabled"]  # an unticked box is not posted
    return client.post(url, data)


@pytest.mark.sweep
def test_switching_t_shirts_off_takes_the_size_off_the_volunteer_form(
    client, volunteer, public_tournament
):
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    assert 'name="tshirt_size"' in client.get(volunteer_url(public_tournament)).content.decode()

    host_client = Client()
    host_client.force_login(make_caller("host", public_tournament))
    _switch_off(host_client, public_tournament)

    assert 'name="tshirt_size"' not in client.get(volunteer_url(public_tournament)).content.decode()
    client.post(
        volunteer_url(public_tournament),
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            **TICK,
            "tshirt_size": "m",
            **wishes(runner),
        },
    )
    person = Person.objects.get(tournament=public_tournament, user=volunteer)
    assert person.tshirt_size == ""  # a size posted anyway is not kept
    # The staff form of a person asks for a size only when T-shirts are on.
    url = reverse("tournament:person_create", kwargs={"slug": public_tournament.slug})
    assert 'name="tshirt_size"' not in host_client.get(url).content.decode()
    public_tournament.tshirts_enabled = True
    public_tournament.save(update_fields=["tshirts_enabled"])
    assert 'name="tshirt_size"' in host_client.get(url).content.decode()
