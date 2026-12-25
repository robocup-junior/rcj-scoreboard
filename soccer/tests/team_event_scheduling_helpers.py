"""Helpers shared between tests, moved out of ``test_team_event_scheduling``."""

import datetime

import pytest

from core.models import TeamEvent
from core.tests.factories import TeamFactory
from soccer.models import Match
from soccer.tests.scheduling_helpers import at, open_field, slot_25


def event(tournament, start, end, *, teams=(), leagues=(), field=None, name="Interview", **kwargs):
    row = TeamEvent.objects.create(
        tournament=tournament,
        name=name,
        starts_at=at(tournament, *start),
        ends_at=at(tournament, *end),
        **kwargs,
    )
    if field:
        row.fields.set([field])
    row.teams.set(teams)
    row.leagues.set(leagues)
    return row


def start_of(match):
    return Match.objects.get(pk=match.pk).scheduled_start


@pytest.fixture
def setup(tournament, league, stage):
    slot_25(tournament)
    pitch = open_field(tournament, start=datetime.time(9), end=datetime.time(12))
    team = TeamFactory(league=league, name="Alpha")
    return tournament, league, stage, pitch, team
