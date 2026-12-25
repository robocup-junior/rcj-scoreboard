"""Fixtures most documents tests share; a module overrides one by defining its own."""

import pytest

from core.tests.factories import LeagueFactory, TournamentFactory
from tests.helpers import make_caller, url


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = make_caller("host", tournament)
    client.force_login(user)
    return user


@pytest.fixture
def hub_url(tournament):
    return url("documents:hub", tournament)
