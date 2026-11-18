"""Fixtures most documents tests share; a module overrides one by defining its own."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.tests.factories import login_host


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    return login_host(client, tournament)


@pytest.fixture
def hub_url(tournament):
    return reverse("documents:hub", kwargs={"slug": tournament.slug})
