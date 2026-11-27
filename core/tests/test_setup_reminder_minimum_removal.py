"""Removing a level's reminders must also remove its own configured floor."""

import json

import pytest
from django.urls import reverse

from core.models import ReminderRule
from core.notifications import reminders, reminders_describe
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("level", ["tournament", "league", "team"])
def test_remove_all_clears_own_floor_and_keeps_other_levels(host_client, tournament, level):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    team = TeamFactory(league=league)
    reminders.seed(tournament)
    selectors = {"tournament": tournament, "category": "match"}
    if level == "league":
        selectors["league"] = league
    elif level == "team":
        selectors["team"] = team
    ReminderRule.objects.update_or_create(
        **selectors,
        defaults={"reminders": reminders.as_entries([40]), "minimum": reminders.as_entries([3])},
    )
    other = TeamFactory(league=league)
    ReminderRule.objects.create(
        tournament=tournament, category="match", team=other, reminders=reminders.as_entries([25])
    )
    response = host_client.post(
        reverse("tournament:setup_reminders", kwargs={"slug": tournament.slug}),
        json.dumps(
            {
                "category": "match",
                "level": {
                    "tournament": "everyone",
                    "league": f"l:teams:{league.pk}",
                    "team": f"t:{team.pk}",
                }[level],
                "verb": "remove",
                "rows": [],
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 200
    rules = reminders.load_rules(tournament)
    target = reminders.Target("match", "soccer", league.pk, team.pk)
    # The tournament floor is retained when only a lower level is removed.
    assert reminders.effective_with_source(rules, target).befores == (
        [] if level == "tournament" else [5]
    )
    other_target = reminders.Target("match", "soccer", league.pk, other.pk)
    assert reminders.effective_with_source(rules, other_target).befores == (
        [25] if level == "tournament" else [25, 5]
    )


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


@pytest.mark.parametrize("verb", ["replace", "add"])
def test_other_editor_verbs_keep_the_selected_rules_minimum(tournament, verb):
    own = ReminderRule.objects.create(
        tournament=tournament,
        category="match",
        reminders=reminders.as_entries([20]),
        minimum=reminders.as_entries([3]),
    )
    reminders_describe.apply(
        tournament, {"type": "tournament"}, reminders_describe.category_sel("match"), verb, [40]
    )
    own.refresh_from_db()
    assert own.minimum == reminders.as_entries([3])
    assert reminders.effective_with_source(
        reminders.load_rules(tournament), reminders.Target("match")
    ).befores == ([40, 3] if verb == "replace" else [40, 20, 3])
