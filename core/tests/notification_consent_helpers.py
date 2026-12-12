"""Helpers shared between tests, moved out of ``test_notification_delivery_consent``."""

import datetime as dt
from types import SimpleNamespace

from core.models import NotificationSettings, ReminderRule
from core.notifications import audience as audience_module
from core.notifications import optin as optins
from core.notifications import reminders
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory


def _at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


def _world(monkeypatch, role="contact"):
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    conf = NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=0)
    for category in (reminders.MATCH, reminders.SHIFT):
        ReminderRule.objects.update_or_create(
            tournament=tournament,
            category=category,
            discipline="",
            league=None,
            team=None,
            item_key="",
            defaults={"reminders": reminders.as_entries([30]), "minimum": []},
        )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    match = MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=team,
        away_team=TeamFactory(league=league),
        field=FieldFactory(tournament=tournament),
        scheduled_start=_at(14),
    )
    email = "person@example.test"
    membership = []
    if role == "contact":
        member = team.contacts.create(email=email, kind="mentor")
    elif role == "referee":
        member = RefereeFactory(tournament=tournament, person__email=email, active=True)
        MatchRefereeFactory(match=match, referee=member)
    else:
        member = team
        membership.append((email, ("team", team.pk)))
        monkeypatch.setattr(
            audience_module,
            "AUDIENCE_SOURCES",
            [
                *audience_module.AUDIENCE_SOURCES,
                lambda t: membership if t.pk == tournament.pk else [],
            ],
        )
    optin = optins.record_optin(tournament, email, source="self")[0]
    return SimpleNamespace(
        tournament=tournament,
        conf=conf,
        team=team,
        match=match,
        email=email,
        optin=optin,
        member=member,
        membership=membership,
    )
