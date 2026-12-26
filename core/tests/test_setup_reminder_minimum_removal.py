"""Removing a level's reminders must also remove its own configured floor."""

import pytest

from core.models import ReminderRule
from core.notifications import reminders, reminders_describe
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def test_removing_item_rule_clears_only_its_own_minimum(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    upper = ReminderRule.objects.create(
        tournament=tournament,
        category="match",
        reminders=reminders.as_entries([20]),
        minimum=reminders.as_entries([5]),
    )
    selected = reminders_describe.Sel(
        "match:1", "soccer.match:1", "match", "soccer", league.pk, "Match"
    )
    item = ReminderRule.objects.create(
        tournament=tournament,
        item_key=selected.rule_key,
        reminders=reminders.as_entries([15]),
        minimum=reminders.as_entries([2]),
    )
    reminders_describe.apply(tournament, {"type": "items"}, [selected], "remove", [])
    item.refresh_from_db()
    upper.refresh_from_db()
    assert item.reminders == item.minimum == []
    assert upper.minimum == reminders.as_entries([5])
    assert reminders.effective_with_source(
        reminders.load_rules(tournament), selected.target
    ).befores == [5]


def test_removing_discipline_floor_keeps_inherited_and_lower_league_floor(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    ReminderRule.objects.create(
        tournament=tournament, category="match", minimum=reminders.as_entries([5])
    )
    own = ReminderRule.objects.create(
        tournament=tournament,
        category="match",
        discipline="soccer",
        minimum=reminders.as_entries([7]),
    )
    lower = ReminderRule.objects.create(
        tournament=tournament,
        category="match",
        league=league,
        reminders=reminders.as_entries([25]),
        minimum=reminders.as_entries([9]),
    )
    reminders_describe.apply(
        tournament,
        {"type": "discipline", "discipline": "soccer"},
        reminders_describe.category_sel("match"),
        "remove",
        [],
    )
    own.refresh_from_db()
    lower.refresh_from_db()
    assert own.minimum == []
    assert lower.minimum == reminders.as_entries([9])
    assert reminders.effective_with_source(
        reminders.load_rules(tournament), reminders.Target("match", "soccer", league.pk)
    ).befores == [25, 9, 5]
