"""Helpers shared between tests, moved out of ``test_notifications_planner``."""

import datetime as dt

import pytest

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes

UTC = dt.UTC


class raw:
    """Queryset updates in test setup bypass the audit trail on purpose."""

    def __init__(self, qs):
        self.qs = qs

    def update(self, **fields):
        with unlogged_writes("test data: the tests move schedules with queryset updates"):
            return self.qs.update(**fields)


def at(hour, minute=0, day=0):
    return dt.datetime(2030, 3, 14 + day, hour, minute, tzinfo=UTC)


def set_rule(
    tournament,
    category="",
    before=(),
    minimum=(),
    *,
    discipline="",
    league=None,
    team=None,
    item_key="",
):
    """Write the rule of one level (the same selectors replace it)."""
    from core.models import ReminderRule
    from core.notifications import reminders

    rule, _ = ReminderRule.objects.update_or_create(
        tournament=tournament,
        category=category,
        discipline=discipline,
        league=league,
        team=team,
        item_key=item_key,
        defaults={
            "reminders": reminders.as_entries(list(before)),
            "minimum": reminders.as_entries(list(minimum)),
        },
    )
    return rule


@pytest.fixture
def world():
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    conf = NotificationSettings.objects.create(
        tournament=tournament,
        enabled=True,
        batch_minutes=10,
    )
    # One reminder 30 minutes before, so these tests need not count three.
    for category in ("match", "shift"):
        set_rule(tournament, category, [30])
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    stage = StageFactory(league=league, status="open")
    home = TeamFactory(league=league, name="Home FC")
    away = TeamFactory(league=league, name="Away FC")
    home.contacts.create(email="h@example.test", kind="mentor")
    optins.record_optin(tournament, "h@example.test", source="host")
    field = FieldFactory(tournament=tournament, name="Table 3")
    match = MatchFactory(
        stage=stage, home_team=home, away_team=away, scheduled_start=at(14, 0), field=field
    )

    class W:
        pass

    w = W()
    w.__dict__.update(
        tournament=tournament,
        conf=conf,
        league=league,
        stage=stage,
        home=home,
        away=away,
        field=field,
        match=match,
    )
    return w


def plan(w, now, **kw):
    return plan_tournament(w.tournament, now, **kw)


def deliveries(kind=None):
    qs = OutboundEmail.objects.all()
    return qs.filter(kind=kind) if kind else qs


def change_world(world):
    plan(world, at(8))  # baseline


def move(world, hour, minute=0):
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(hour, minute))
