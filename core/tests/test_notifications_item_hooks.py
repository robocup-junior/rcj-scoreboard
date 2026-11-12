"""Item hooks that non-game providers use (#435): a per-item reminder lead, a kind label, and
items that followers of a team do not get (#184)."""

import datetime as dt

import pytest

from core.models import NotificationSettings, OutboundEmail, ReminderRule
from core.notifications import items as items_module
from core.notifications import optin as optins
from core.notifications.audience import Audience, FollowerPrefs
from core.notifications.items import Item
from core.notifications.planner import _recipient_items, plan_tournament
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
    made = {}

    def provider(_tournament):
        return [
            Item(
                key="slot:1",
                scope=("team", team.pk),
                title="Interview",
                start=at(14),
                fp={"start": at(14).isoformat(), "field": "Room B", "status": "scheduled"},
                rule_key="slot:1",
                extra={"kind_label": "Interview"} if made.get("kind") else {},
                public=made.get("public", True),
            )
        ]

    monkeypatch.setattr(items_module, "PROVIDERS", [provider])
    return tournament, team, made


def reminders():
    return OutboundEmail.objects.filter(kind="reminder")


def test_an_items_own_reminders_override_the_tournament_rule(world):
    tournament, _team, _made = world
    ReminderRule.objects.create(
        tournament=tournament, item_key="slot:1", reminders=[{"before": 15}]
    )  # the item's own reminders: an item rule
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 30))
    assert not reminders()
    plan_tournament(tournament, at(13, 45))
    assert reminders().count() == 1


def test_without_an_item_lead_the_tournament_lead_applies(world):
    tournament, _team, _made = world
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 30))
    assert reminders().count() == 1


def test_a_kind_label_makes_the_reminder_read_by_kind_and_place(world):
    tournament, _team, made = world
    made["kind"] = True
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 30))
    (reminder,) = reminders()
    assert reminder.subject == "Reminder: Interview in 30 minutes, Room B"
    assert reminder.payload["lines"] == ["Interview in 30 minutes, Room B."]


def test_a_follower_only_gets_public_items_and_a_contact_gets_all(world):
    _tournament, team, _made = world
    private = Item("k", ("team", team.pk), "t", at(14), {}, public=False)
    public = Item("p", ("team", team.pk), "t", at(14), {})

    class Ctx:
        items = {("team", team.pk): [private, public]}

    follower = Audience("f@example.test", FollowerPrefs("tok"), follow_team_ids={team.pk})
    contact = Audience("a@example.test", FollowerPrefs("tok"), team_ids={team.pk})
    both = Audience(
        "b@example.test", FollowerPrefs("tok"), team_ids={team.pk}, follow_team_ids={team.pk}
    )
    assert set(_recipient_items(Ctx, follower)) == {"p"}
    assert set(_recipient_items(Ctx, contact)) == {"k", "p"}
    assert set(_recipient_items(Ctx, both)) == {"k", "p"}
