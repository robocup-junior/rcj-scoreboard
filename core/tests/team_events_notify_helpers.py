"""Helpers shared between tests, moved out of ``test_team_events_notify``."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.utils import timezone

from core.fields.locations import room
from core.models import NotificationSettings, ReminderRule, TeamEvent
from core.notifications import optin as optins
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

UTC = dt.UTC


SECRET = "Jury 2: private note"


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=UTC)


def build_world():
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=10)
    # The old tournament lead time: a wildcard rule, everything 30 minutes before.
    ReminderRule.objects.update_or_create(  # the seed's wildcard row, 30 minutes before
        tournament=tournament,
        category="",
        discipline="",
        league=None,
        team=None,
        item_key="",
        defaults={"reminders": [{"before": 30}]},
    )
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    team = TeamFactory(league=league, name="Alpha")
    team.contacts.create(email="a@example.test", kind="mentor")
    optins.record_optin(tournament, "a@example.test", source="host")

    return SimpleNamespace(tournament=tournament, league=league, team=team)


@pytest.fixture
def world():
    return build_world()


def make(w, *, published=True, public=False, lead=None, hour=14, **fields):
    row = TeamEvent.objects.create(
        tournament=w.tournament,
        name="Interview",
        kind="interview",
        starts_at=at(hour),
        ends_at=at(hour, 15),
        staff=SECRET,
        published_at=timezone.now() if published else None,
        public=public,
        **fields,
    )
    row.fields.set([room(w.tournament, "Room B")])
    row.teams.set([w.team])
    if lead is not None:  # the event's own reminders are an item rule
        ReminderRule.objects.create(
            tournament=w.tournament, item_key=f"event:{row.pk}", reminders=[{"before": lead}]
        )
    return row
