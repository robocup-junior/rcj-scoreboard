"""Item hooks that non-game providers use (#435): a per-item reminder lead, and items that
followers of a team do not get (#184)."""

import datetime as dt

import pytest

from core.models import NotificationSettings, OutboundEmail, ReminderRule
from core.notifications import items as items_module
from core.notifications import optin as optins
from core.notifications.audience import Audience, FollowerPrefs
from core.notifications.items import Item
from core.notifications.planner import plan_tournament, recipient_items
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db

UTC = dt.UTC


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=UTC)


@pytest.fixture
def world(monkeypatch):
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
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    team.contacts.create(email="a@example.test", kind="mentor")
    optins.record_optin(tournament, "a@example.test", source="host")

    def all_items(_tournament):
        return [
            Item(
                key="slot:1",
                scope=("team", team.pk),
                title="Alpha with the jury",
                start=at(14),
                fp={"start": at(14).isoformat(), "field": "Room B", "status": "scheduled"},
                rule_key="slot:1",
            ),
            Item(
                key="slot:2",
                scope=("team", team.pk),
                title="Briefing",
                start=at(15),
                fp={"start": at(15).isoformat(), "field": "Room B", "status": "scheduled"},
                rule_key="slot:2",
            ),
        ]

    monkeypatch.setattr(items_module, "all_items", all_items)
    return tournament, team


def test_item_hooks_set_the_lead_and_who_gets_the_item(world):
    tournament, team = world
    ReminderRule.objects.create(
        tournament=tournament, item_key="slot:2", reminders=[{"before": 15}]
    )  # the item's own reminders: an item rule
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 30))
    # Without an item lead the tournament lead applies.
    (reminder,) = OutboundEmail.objects.filter(kind="reminder")
    assert reminder.subject == "Reminder: Alpha with the jury at Thu 14 Mar 14:00 UTC"
    assert reminder.lines == ["Alpha with the jury, Thu 14 Mar 14:00 UTC, Room B."]
    plan_tournament(tournament, at(14, 30))  # the item's own 15 minutes win over the 30
    assert OutboundEmail.objects.filter(kind="reminder").count() == 1
    plan_tournament(tournament, at(14, 45))
    assert OutboundEmail.objects.filter(kind="reminder").count() == 2

    private = Item("k", ("team", team.pk), "t", at(14), {}, public=False)
    public = Item("p", ("team", team.pk), "t", at(14), {})

    items = {("team", team.pk): [private, public]}
    follower = Audience("f@example.test", FollowerPrefs("tok"), follow_team_ids={team.pk})
    contact = Audience("a@example.test", FollowerPrefs("tok"), team_ids={team.pk})
    both = Audience(
        "b@example.test", FollowerPrefs("tok"), team_ids={team.pk}, follow_team_ids={team.pk}
    )
    assert set(recipient_items(items, follower)) == {"p"}
    assert set(recipient_items(items, contact)) == {"k", "p"}
    assert set(recipient_items(items, both)) == {"k", "p"}
