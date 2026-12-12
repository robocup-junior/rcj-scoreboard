"""Helpers shared between tests, moved out of ``test_team_events_publish``."""

import datetime

import pytest

from core.fields.locations import room
from core.models import TeamEvent
from core.tests.factories import TeamFactory


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


def make(tournament, team, **fields):
    row = TeamEvent.objects.create(
        tournament=tournament,
        name=fields.pop("name", "Briefing"),
        starts_at=at(tournament, 10),
        ends_at=at(tournament, 10, 30),
        **fields,
    )
    row.fields.set([room(tournament, "Room B")])
    row.teams.set([team])
    return row


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Alpha")
