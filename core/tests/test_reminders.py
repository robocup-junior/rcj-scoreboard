"""Reminder rules: which rule wins for an item, and what the minimum adds (P-N3)."""

import itertools

import pytest
from django.http import QueryDict

from core import reminders
from core.models import ReminderRule

ITEM = reminders.Target(
    category="match", discipline="soccer", league_id=5, team_id=7, item_key="soccer.match:12"
)
_ids = itertools.count(1)

# The selectors that make each level, for an item that every one of them matches.
LEVEL_SELECTORS = {
    "item": {"item_key": "soccer.match:12"},
    "team": {"team_id": 7},
    "league": {"league_id": 5},
    "discipline": {"discipline": "soccer"},
    "tournament": {},
}


def rule(before, minimum=(), *, category="match", **selectors):
    return ReminderRule(
        pk=next(_ids),
        tournament_id=1,
        category=category,
        reminders=reminders.as_entries(list(before)),
        minimum=reminders.as_entries(list(minimum)),
        **selectors,
    )


def befores(found):
    return [e["before"] for e in found if "before" in e]


@pytest.mark.parametrize(
    ("higher", "lower"),
    list(itertools.combinations(list(LEVEL_SELECTORS), 2)),
    ids=lambda v: v,
)
def test_the_more_specific_level_wins(higher, lower):
    rules = [
        rule([1], **LEVEL_SELECTORS[lower]),
        rule([2], **LEVEL_SELECTORS[higher]),
    ]
    assert befores(reminders.resolve(rules, ITEM)) == [2]
    assert befores(reminders.resolve(rules[::-1], ITEM)) == [2]  # not the order they come in


def test_a_set_category_beats_the_wildcard_at_the_same_level():
    rules = [rule([30], category=""), rule([10], category="match")]
    assert befores(reminders.resolve(rules, ITEM)) == [10]


def test_a_more_specific_wildcard_beats_a_less_specific_set_category():
    # "this team: everything 30 minutes before" beats "the league's matches: 10 minutes".
    rules = [rule([10], league_id=5), rule([30], category="", team_id=7)]
    assert befores(reminders.resolve(rules, ITEM)) == [30]


def test_no_rule_means_no_reminder():
    assert reminders.resolve([], ITEM) == []
    other_league = rule([10], league_id=99)
    other_category = rule([10], category="lunch")
    other_item = rule([10], item_key="soccer.match:13")
    assert reminders.resolve([other_league, other_category, other_item], ITEM) == []


def test_a_rule_for_a_deleted_item_is_ignored():
    stale = rule([99], item_key="soccer.match:404")
    assert befores(reminders.resolve([rule([15]), stale], ITEM)) == [15]


def test_the_minimum_of_a_rule_above_is_always_added():
    rules = [rule([15], [5]), rule([60], team_id=7)]
    found = reminders.effective_with_source(rules, ITEM)
    assert befores(found.reminders) == [60, 5]
    assert found.minimum == [5]
    assert found.level == "team"


def test_the_winners_own_minimum_is_added_too():
    assert befores(reminders.resolve([rule([15], [5, 3])], ITEM)) == [15, 5, 3]


def test_a_minimum_of_a_rule_that_does_not_match_is_ignored():
    rules = [rule([15], [5], league_id=99), rule([60], team_id=7)]
    assert befores(reminders.resolve(rules, ITEM)) == [60]


def test_an_empty_team_rule_still_gets_the_minimum():
    rules = [rule([15], [5]), rule([], team_id=7)]
    assert befores(reminders.resolve(rules, ITEM)) == [5]


def test_fixed_times_are_kept_and_never_the_minimum_of_a_lower_level():
    at = "2030-03-14T18:00:00+00:00"
    winner = rule([], item_key="soccer.match:12")
    winner.reminders = [{"at": at}]
    found = reminders.resolve([rule([15], [5]), winner], ITEM)
    assert found == [{"before": 5}, {"at": at}]


def test_points_are_stable_keys_before_the_start():
    import datetime as dt

    start = dt.datetime(2030, 3, 14, 14, 0, tzinfo=dt.UTC)
    at = dt.datetime(2030, 3, 14, 9, 0, tzinfo=dt.UTC)
    entries = reminders.as_entries([15, 5], [at, start + dt.timedelta(hours=1)])
    got = dict(reminders.points(entries, start))
    assert got["m15"] == start - dt.timedelta(minutes=15)
    assert got["m5"] == start - dt.timedelta(minutes=5)
    assert got[f"a{int(at.timestamp())}"] == at
    assert len(got) == 3  # a fixed time after the start is dropped


def test_a_lower_rule_may_not_drop_the_minimum():
    rules = [rule([15], [5])]
    below_team = (0, 1, 0, 0, 1)
    assert reminders.check_lower_level(rules, ITEM, [60, 5], below_team) == [60, 5]
    with pytest.raises(reminders.ReminderError):
        reminders.check_lower_level(rules, ITEM, [60], below_team)


def test_specificity_and_level():
    assert reminders.specificity(rule([1])) == (0, 0, 0, 0, 1)
    assert reminders.specificity(rule([1], category="", team_id=7)) == (0, 1, 0, 0, 0)
    assert [reminders.level(rule([1], **s)) for s in LEVEL_SELECTORS.values()] == list(
        LEVEL_SELECTORS
    )


def test_parse_rows_reads_numbers_and_units_and_refuses_nonsense():
    post = QueryDict("x__value=1&x__unit=days&x__value=6&x__unit=hours&x__value=&x__unit=minutes")
    assert reminders.parse_rows(post, "x") == [1440, 360]
    with pytest.raises(reminders.ReminderError):
        reminders.parse_rows(QueryDict("x__value=abc&x__unit=minutes"), "x")
    with pytest.raises(reminders.ReminderError):
        reminders.parse_rows(QueryDict("x__value=99&x__unit=days"), "x")
    assert reminders.describe(1440) == "1 day" and reminders.describe(90) == "90 minutes"
