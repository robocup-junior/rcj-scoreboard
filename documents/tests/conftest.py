"""Fixtures most documents tests share; a module overrides one by defining its own."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


@pytest.fixture
def hub_url(tournament):
    return reverse("documents:hub", kwargs={"slug": tournament.slug})
