"""Fixtures shared by the ``test_autoplace*`` modules."""

import pytest

from soccer.tests.scheduling_helpers import eligible_referee, open_field


@pytest.fixture(autouse=True)
def no_rest(tournament):
    """The placement tests below predate the rest rule; rest has its own tests."""
    template = tournament.schedule_template
    template.rest_threshold_minutes = 0
    template.save()


@pytest.fixture
def field(tournament):
    return open_field(tournament)


@pytest.fixture
def ref(league):
    return eligible_referee(league)
