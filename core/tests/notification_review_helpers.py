"""Functional regressions for notification review findings, with passing controls."""

import datetime as dt
from types import SimpleNamespace

import pytest

from core.notifications import optin
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

BASE_URL = "https://scoreboard.example.test"


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


@pytest.fixture
def schedule():
    tournament = TournamentFactory(timezone="UTC", start_date=at(0).date(), end_date=at(0).date())
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league, status="open")
    home = TeamFactory(league=league, name="Home FC")
    away = TeamFactory(league=league, name="Away FC")
    home.contacts.create(email="mentor@example.test", kind="mentor")
    optin.record_optin(tournament, "mentor@example.test", source="host")
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        scheduled_start=at(14),
        field=FieldFactory(tournament=tournament, name="Table 3"),
    )
    return SimpleNamespace(tournament=tournament, match=match)
