"""Fixtures and URLs shared by the volunteer view tests."""

import pytest
from django.urls import reverse

from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    StaffGrantFactory,
    UserFactory,
    VolunteerEventFactory,
    VolunteerRoleFactory,
)


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _sport_url(sport, tournament):
    return reverse(f"{sport}:volunteers", kwargs={"slug": tournament.slug})


def _committee_client(client, tournament, sport):
    user = UserFactory()
    StaffGrantFactory(tournament=tournament, user=user, role=f"{sport}.committee")
    client.force_login(user)
    return client


@pytest.fixture
def tour(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then.

    No default roles (#413): these tests are about the file's own roles, and a default
    would add staff grants and the staff confirmation to every import.
    """
    public_tournament.default_roles_excluded = list(ROLES)
    public_tournament.save()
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
        "maze": VolunteerRoleFactory(tournament=tour, league=rescue, name="Maze Judge"),
        "timekeeper": VolunteerRoleFactory(tournament=tour, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tour, name="RoboCup Bordeaux", year=2023),
    }
