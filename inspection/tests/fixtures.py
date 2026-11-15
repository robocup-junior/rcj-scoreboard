"""Fixtures of the inspection tests of every app (a pytest plugin, registered in the root
conftest): the soccer and rescue inspection tests use them too. Factories are imported inside
the fixtures, as the root conftest is read before the models are."""

import pytest


@pytest.fixture
def profile(league):
    """A league inspected at one Infrared checklist, one robot per team."""
    from inspection.tests.factories import LeagueInspectionFactory

    return LeagueInspectionFactory(league=league, category="infrared", robots_per_team=1)


@pytest.fixture
def team(league):
    from core.tests.factories import TeamFactory

    return TeamFactory(league=league)


@pytest.fixture
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def inspector_client(client, tournament):
    from inspection.tests.factories import staff_client

    return staff_client(client, tournament, "soccer.inspector")


@pytest.fixture
def committee_client(client, tournament):
    from inspection.tests.factories import staff_client

    return staff_client(client, tournament, "soccer.committee")
