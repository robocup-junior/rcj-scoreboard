"""The applications list in groups by the league of the first wish, and the tournament's T-shirt
switch on the volunteer form."""

import pytest
from django.test import Client
from django.urls import reverse

from core.people.models import Person
from core.tests.factories import LeagueFactory, RoleFactory, make_applicant
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from tests.helpers import make_caller, shown_rules

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _groups(client, tournament, **query):
    url = reverse("tournament:applications", kwargs={"slug": tournament.slug})
    groups = client.get(url, query).context["groups"]
    return [(g.label, sorted(p.last_name for p in g.people), g.folded) for g in groups]


def _wishing(tournament, last_name, *wished):
    """An applicant whose wishes are ``wished`` in that order: ``(role name, league or None)``."""
    person = make_applicant(tournament=tournament, referee=False, last_name=last_name)
    person.preferred_roles = [
        {"rank": rank, "role_name": name, "league": league.name if league else None}
        for rank, (name, league) in enumerate(wished, start=1)
    ]
    person.save(update_fields=["preferred_roles"])
    return person


@pytest.fixture
def applicants(tournament):
    soccer = LeagueFactory(tournament=tournament, name="Soccer Open", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, name="Rescue Line", league_type="rescue")
    RoleFactory(tournament=tournament, name="Runner")
    _wishing(tournament, "Ada", ("Referee", soccer), ("Referee", rescue))
    _wishing(tournament, "Bell", ("Referee", rescue))
    _wishing(tournament, "Curie", ("Runner", None), ("Referee", soccer))
    _wishing(tournament, "Dirac")
    return tournament


def test_applications_are_grouped_by_the_league_of_the_first_wish_and_the_sport_filter_folds(
    applicants, host_client
):
    assert _groups(host_client, applicants) == [
        ("Rescue", ["Bell"], False),
        ("Soccer", ["Ada"], False),
        ("General Volunteers", ["Curie", "Dirac"], False),
    ]
    # The sport filter keeps the other groups folded.
    groups = _groups(host_client, applicants, sport="rescue")
    assert ("Rescue", ["Bell"], False) in groups
    assert all(folded for label, _, folded in groups if label != "Rescue")
    # Ada wishes Rescue second: she stays on the list, in her first wish's (folded) group.
    assert ("Soccer", ["Ada"], True) in groups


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
