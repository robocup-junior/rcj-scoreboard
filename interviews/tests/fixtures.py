"""Fixtures of the interviews tests (a pytest plugin, registered in the root conftest). Factories
are imported inside the fixtures, as the root conftest is read before the models are."""

import pytest


@pytest.fixture
def interview(league):
    """The soccer ``league``'s interview with the two-block rubric of ``factories.RUBRIC``."""
    from interviews.tests.factories import InterviewFactory

    return InterviewFactory(league=league)


@pytest.fixture
def interviewer(tournament):
    """A user holding ``soccer.interviewer`` in ``tournament``."""
    from interviews.tests.factories import interviewer_user

    return interviewer_user(tournament)


@pytest.fixture
def interviewer_client(client, interviewer):
    client.force_login(interviewer)
    return client


@pytest.fixture
def organizer_client(client, tournament):
    """A soccer committee member (``Cap.INTERVIEWS_CONFIGURE``)."""
    from inspection.tests.factories import staff_client

    return staff_client(client, tournament, "soccer.committee")
