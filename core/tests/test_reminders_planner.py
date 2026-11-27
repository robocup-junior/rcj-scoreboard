"""Several reminders per kind in the planner: defaults, own list, minimum, one-off times (S16, S26)."""

import pytest
from django.utils import timezone

from core.models import ReminderRule
from core.notifications import reminders
from core.notifications.planner import plan_tournament
from core.tests.factories import TournamentFactory
from core.tests.test_notifications_planner import (  # noqa: F401
    at,
    deliveries,
    raw,
    set_rule,
    world,
)

pytestmark = pytest.mark.django_db


def plan(w, now):
    return plan_tournament(w.tournament, now)


def match_rule(w, before, minimum=(), **selectors):
    return set_rule(w.tournament, "match", before, minimum, **selectors)


def test_the_seed_rows_are_the_decided_ones(world):  # noqa: F811
    fresh = TournamentFactory()
    reminders.seed(fresh)
    reminders.seed(fresh)  # idempotent
    rows = {r.category: r for r in ReminderRule.objects.filter(tournament=fresh)}
    assert set(rows) == {"match", "shift", "briefing", "", "lunch"}
    assert [e["before"] for e in rows["match"].reminders] == [15, 10, 5]
    assert [e["before"] for e in rows["match"].minimum] == [5]
    assert [e["before"] for e in rows["shift"].reminders] == [12]
    assert [e["before"] for e in rows["briefing"].reminders] == [1440, 360, 15]
    assert [e["before"] for e in rows[""].reminders] == [30]  # the wildcard (INT-2 b)
    assert rows["lunch"].reminders == []  # lunch: an empty row, so nothing
    # Creating the settings seeds the same rows.
    assert ReminderRule.objects.filter(tournament=world.tournament).count() == 5


def test_a_single_rule_reminds_once(world):  # noqa: F811
    plan(world, at(8))
    plan(world, at(13, 29))
    assert not deliveries("reminder")
    plan(world, at(13, 30))
    assert deliveries("reminder").count() == 1


def test_a_match_gets_three_reminders_at_15_10_and_5_minutes(world):  # noqa: F811
    match_rule(world, [15, 10, 5])
    plan(world, at(8))
    plan(world, at(13, 44))
    assert not deliveries("reminder")
    plan(world, at(13, 45))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 49))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 50))
    plan(world, at(13, 50))
    assert deliveries("reminder").count() == 2
    plan(world, at(13, 55))
    plan(world, at(13, 56))
    assert deliveries("reminder").count() == 3
    keys = list(deliveries("reminder").values_list("dedupe_key", flat=True))
    assert len(set(keys)) == 3


def test_a_reminder_already_past_due_when_the_pass_runs_is_still_sent_once(world):  # noqa: F811
    # A reminder 4 hours before the match, and the first pass that sees it runs 3 hours before.
    match_rule(world, [240])
    plan(world, at(8))
    plan(world, at(11, 0))
    assert deliveries("reminder").count() == 1
    plan(world, at(11, 5))
    plan(world, at(13, 0))
    assert deliveries("reminder").count() == 1


def test_reminders_that_fall_due_together_go_out_once(world):  # noqa: F811
    match_rule(world, [15, 10, 5])
    plan(world, at(8))
    plan(world, at(13, 56))  # all three are overdue
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 57))
    assert deliveries("reminder").count() == 1


def test_a_team_rule_replaces_the_tournaments_for_that_team(world):  # noqa: F811
    match_rule(world, [15, 10, 5])
    match_rule(world, [60], team=world.home)
    plan(world, at(8))
    plan(world, at(13, 0))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 45))  # the host's 15 minutes does not apply to this team
    assert deliveries("reminder").count() == 1


def test_the_minimum_is_added_to_a_teams_own_list(world):  # noqa: F811
    match_rule(world, [15], [5])
    match_rule(world, [60], team=world.home)
    plan(world, at(8))
    plan(world, at(13, 0))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 55))
    assert deliveries("reminder").count() == 2  # the 5-minute minimum, though the team dropped it


def test_a_shift_rule_changes_only_that_matchs_referees(world):  # noqa: F811
    from core.notifications.items import all_items

    items = {i.key: i for i in all_items(world.tournament)}
    match_item = next(i for i in items.values() if i.category == "match")
    assert match_item.rule_key == f"soccer.match:{world.match.pk}"
    set_rule(world.tournament, "shift", [90], item_key=f"shift:{world.match.pk}")
    shift = type(match_item)(
        key="x",
        scope=("referee", 1),
        title="",
        start=None,
        fp={},
        category="shift",
        discipline="soccer",
        league_id=world.league.pk,
        rule_key=f"shift:{world.match.pk}",
    )
    other = type(shift)(**{**shift.__dict__, "rule_key": f"shift:{world.match.pk + 1}"})
    rules = reminders.load_rules(world.tournament)
    assert reminders.resolve(rules, shift.target) == [{"before": 90}]
    assert reminders.resolve(rules, other.target) == [{"before": 30}]


def test_a_one_off_event_reminds_at_a_fixed_time(world):  # noqa: F811
    from core.models import TeamEvent

    event = TeamEvent.objects.create(
        tournament=world.tournament,
        name="Opening ceremony",
        kind="ceremony",
        starts_at=at(9, 0, day=1),
        ends_at=at(9, 30, day=1),
        published_at=timezone.now(),
        public=True,
    )
    # A fixed time is an item rule of the event (``event:<pk>``), not a time before its start.
    ReminderRule.objects.create(
        tournament=world.tournament,
        item_key=f"event:{event.pk}",
        reminders=[{"at": at(18, 0).isoformat()}],
    )
    plan(world, at(8))
    plan(world, at(17, 59))
    assert not deliveries("reminder").filter(dedupe_key__contains=f"event:{event.pk}")
    plan(world, at(18, 0))
    assert deliveries("reminder").filter(dedupe_key__contains=f"event:{event.pk}").count() == 1


def test_a_reminder_row_names_its_item(world):  # noqa: F811
    plan(world, at(8))
    plan(world, at(13, 30))
    row = deliveries("reminder").get()
    assert row.item_kind == "match"
    assert row.item_key == f"soccer.match:{world.match.pk}:{world.home.pk}"


def test_the_dry_run_lists_one_upcoming_entry_per_future_point(world):  # noqa: F811
    match_rule(world, [15, 10, 5])
    plan(world, at(8))
    (recipient,) = plan_tournament(world.tournament, at(9), dry_run=True)
    assert [u.point for u in sorted(recipient.upcoming, key=lambda u: u.when)] == [
        "m15",
        "m10",
        "m5",
    ]
    first = min(recipient.upcoming, key=lambda u: u.when)
    assert first.item_kind == "match" and first.when == at(13, 45) and first.start == at(14, 0)
    assert first.item_key == f"soccer.match:{world.match.pk}:{world.home.pk}"
    # A real pass lists nothing and writes nothing extra; a dry run changes nothing.
    assert not deliveries()
    (later,) = plan_tournament(world.tournament, at(13, 46), dry_run=True)
    assert [u.point for u in later.upcoming] == ["m10", "m5"]


def test_a_held_change_says_until_when(world):  # noqa: F811
    from soccer.models import Match

    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(18, 0))
    plan(world, at(8))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(19, 0))
    plan(world, at(9))
    (recipient,) = plan_tournament(world.tournament, at(9, 5), dry_run=True)
    assert recipient.held_until == at(9, 10)
    assert "collecting changes until" in recipient.held


def test_an_interview_gets_the_wildcard_thirty_minutes_and_lunch_gets_nothing():
    fresh = TournamentFactory()
    reminders.seed(fresh)
    rules = reminders.load_rules(fresh)
    interview = reminders.Target(category="interview")
    lunch = reminders.Target(category="lunch")
    assert [e["before"] for e in reminders.resolve(rules, interview)] == [30]
    assert reminders.resolve(rules, lunch) == []
    # The match rule still wins over the wildcard.
    assert [e["before"] for e in reminders.resolve(rules, reminders.Target(category="match"))] == [
        15,
        10,
        5,
    ]


def test_back_to_the_suggested_reminders_restores_the_wildcard_and_lunch(world):  # noqa: F811
    ReminderRule.objects.filter(tournament=world.tournament, category="").update(
        reminders=[{"before": 99}], updated_at=timezone.now()
    )
    ReminderRule.objects.filter(tournament=world.tournament, category="lunch").update(
        reminders=[{"before": 10}], updated_at=timezone.now()
    )
    reminders.restore_suggested(world.tournament)
    rules = reminders.load_rules(world.tournament)
    assert [e["before"] for e in reminders.resolve(rules, reminders.Target(category="x"))] == [30]
    assert reminders.resolve(rules, reminders.Target(category="lunch")) == []
