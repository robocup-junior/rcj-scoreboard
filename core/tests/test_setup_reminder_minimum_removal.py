"""Removing a level's reminders must also remove its own configured floor."""

import pytest

from core.models import ReminderRule
from core.notifications import reminders
from core.notifications.reminders_describe import Level, ReminderPanel, Sel
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.notification_settings_helpers import post_reminders

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
def test_remove_all_clears_own_floor_and_keeps_other_levels(host_client, tournament):
    """Team, league, then tournament level in one world: each removal leaves the levels above it
    (the tournament floor stays while only a lower level goes)."""
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    team = TeamFactory(league=league)
    other = TeamFactory(league=league)
    reminders.seed(tournament)
    ReminderRule.objects.create(
        tournament=tournament, category="match", team=other, reminders=reminders.as_entries([25])
    )
    levels = {
        "team": ({"team": team}, f"t:{team.pk}"),
        "league": ({"league": league}, f"l:teams:{league.pk}"),
        "tournament": ({}, "everyone"),
    }
    for level, (selectors, picked_level) in levels.items():
        ReminderRule.objects.update_or_create(
            tournament=tournament,
            category="match",
            **{"team": None, "league": None, "discipline": "", "item_key": "", **selectors},
            defaults={
                "reminders": reminders.as_entries([40]),
                "minimum": reminders.as_entries([3]),
            },
        )
        response = post_reminders(
            host_client, tournament, category="match", level=picked_level, verb="remove", rows=[]
        )
        assert response.status_code == 200, level
        rules = reminders.load_rules(tournament)
        target = reminders.Target("match", "soccer", league.pk, team.pk)
        # The tournament floor is retained when only a lower level is removed.
        assert reminders.effective_with_source(rules, target).befores == (
            [] if level == "tournament" else [5]
        ), level
        other_target = reminders.Target("match", "soccer", league.pk, other.pk)
        assert reminders.effective_with_source(rules, other_target).befores == (
            [25] if level == "tournament" else [25, 5]
        ), level


def test_removing_item_rule_clears_only_its_own_minimum(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    upper = ReminderRule.objects.create(
        tournament=tournament,
        category="match",
        reminders=reminders.as_entries([20]),
        minimum=reminders.as_entries([5]),
    )
    selected = Sel("match:1", "soccer.match:1", "match", "soccer", league.pk, "Match")
    item = ReminderRule.objects.create(
        tournament=tournament,
        item_key=selected.rule_key,
        reminders=reminders.as_entries([15]),
        minimum=reminders.as_entries([2]),
    )
    ReminderPanel(tournament).apply(Level("items"), [selected], "remove", [], None)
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
    ReminderPanel(tournament).apply(
        Level("discipline", discipline="soccer"), [Sel(category="match")], "remove", [], None
    )
    own.refresh_from_db()
    lower.refresh_from_db()
    assert own.minimum == []
    assert lower.minimum == reminders.as_entries([9])
    assert reminders.effective_with_source(
        reminders.load_rules(tournament), reminders.Target("match", "soccer", league.pk)
    ).befores == [25, 9, 5]


@pytest.mark.sweep
def test_other_editor_verbs_keep_the_selected_rules_minimum(tournament):
    for verb, expected in [("replace", [40, 3]), ("add", [40, 20, 3])]:
        own, _ = ReminderRule.objects.update_or_create(
            tournament=tournament,
            category="match",
            defaults={
                "reminders": reminders.as_entries([20]),
                "minimum": reminders.as_entries([3]),
            },
        )
        ReminderPanel(tournament).apply(
            Level("tournament"),
            [Sel(category="match")],
            verb,
            reminders.as_entries([40]),
            None,
        )
        own.refresh_from_db()
        assert own.minimum == reminders.as_entries([3]), verb
        assert (
            reminders.effective_with_source(
                reminders.load_rules(tournament), reminders.Target("match")
            ).befores
            == expected
        ), verb
