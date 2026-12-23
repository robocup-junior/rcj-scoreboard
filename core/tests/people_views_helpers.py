"""Helpers shared between tests, moved out of ``test_people_views``."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, RoleFactory, UserFactory, VolunteerEventFactory
from tests.helpers import give_permission


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


@pytest.fixture
def tour(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then.

    No default roles (#413): these tests are about the file's own roles, and a default
    would add staff grants and the staff confirmation to every import.
    """
    public_tournament.default_roles.clear()
    return public_tournament


@pytest.fixture
def vocabulary(tour):
    rescue = LeagueFactory(
        tournament=tour, name="Rescue", abbrev="RES", order=1, league_type="rescue"
    )
    soccer = LeagueFactory(tournament=tour, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": RoleFactory(tournament=tour, league=rescue, name="Maze Judge"),
        "timekeeper": RoleFactory(tournament=tour, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tour, name="RoboCup Bordeaux", year=2023),
    }


FETCH = {"X-Requested-With": "fetch"}


def _committee(client, tournament, sport="rescue"):
    chair = UserFactory()
    give_permission(chair, tournament, f"{sport}.committee")
    client.force_login(chair)
    return chair


def _grid_save(client, tournament, person, tokens, *, shown=None):
    return client.post(
        _url("people_inline_assign", tournament),
        {
            "row": [person.pk],
            f"row_type_{person.pk}": person.league_type,
            f"row_roles_{person.pk}": tokens,
            f"shown_{person.pk}": tokens if shown is None else shown,
        },
        headers=FETCH,
    )
