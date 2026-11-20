"""Published length changes reach both teams and referees."""

import datetime as dt

import pytest

from core.models import NotifiedItemState, OutboundEmail
from core.notifications.optin import record_optin
from core.notifications.planner import plan_tournament
from soccer.tests import test_publish_changes as base
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db
world = base.world


def setup_recipient_states(world):
    match = world.match(1, home_team=world.mine, away_team=world.rival)
    ref = RefereeFactory(tournament=world.t, person__email="ref@example.test")
    MatchRefereeFactory(match=match, referee=ref)
    record_optin(world.t, "ref@example.test", source="host")
    base.publish(world, match)
    plan_tournament(world.t, base.at(8))
    return match


def change_and_publish(world, match):
    base.resave(match, duration=dt.timedelta(minutes=55))
    base.publish(world, match)
    plan_tournament(world.t, base.at(8, 1))
    plan_tournament(world.t, base.at(8, 12))


def change_mails():
    return OutboundEmail.objects.filter(kind="change")


def test_duration_only_change_notifies_team_and_referee(world):
    match = setup_recipient_states(world)
    change_and_publish(world, match)
    addresses = set(change_mails().values_list("to_email", flat=True))
    assert addresses == {"mum@example.test", "ref@example.test"}
    for delivery in change_mails():
        assert any("end" in line.lower() for line in delivery.payload["lines"])


def test_existing_states_are_seeded_silently_before_later_change(world):
    match = setup_recipient_states(world)
    for state in NotifiedItemState.objects.filter(tournament=world.t):
        for name in ("notified_fp", "current_fp"):
            value = getattr(state, name)
            if value is not None:
                value.pop("end", None)
        state.save(update_fields=["notified_fp", "current_fp"])
    plan_tournament(world.t, base.at(8, 1))
    plan_tournament(world.t, base.at(8, 12))
    assert not change_mails().exists()
    assert all(
        "end" in state.notified_fp for state in NotifiedItemState.objects.filter(tournament=world.t)
    )
    base.resave(match, duration=dt.timedelta(minutes=55))
    base.publish(world, match)
    plan_tournament(world.t, base.at(8, 13))
    plan_tournament(world.t, base.at(8, 24))
    assert set(change_mails().values_list("to_email", flat=True)) == {
        "mum@example.test",
        "ref@example.test",
    }


def remove_legacy_end(world):
    for state in NotifiedItemState.objects.filter(tournament=world.t):
        for name in ("notified_fp", "current_fp"):
            fp = getattr(state, name)
            if fp is not None:
                fp.pop("end", None)
        state.save(update_fields=["notified_fp", "current_fp"])


def test_first_duration_republish_preserves_legacy_baseline(world):
    match = setup_recipient_states(world)
    remove_legacy_end(world)
    base.resave(match, duration=dt.timedelta(minutes=55))
    base.publish(world, match)
    plan_tournament(world.t, base.at(8, 1))
    plan_tournament(world.t, base.at(8, 12))
    assert set(change_mails().values_list("to_email", flat=True)) == {
        "mum@example.test",
        "ref@example.test",
    }
    assert all(any("end" in line.lower() for line in d.payload["lines"]) for d in change_mails())


def test_first_duration_republish_keeps_older_pending_move(world):
    match = setup_recipient_states(world)
    base.resave(match, scheduled_start=base.at(15))
    base.publish(world, match)
    plan_tournament(world.t, base.at(8, 1))
    remove_legacy_end(world)
    base.resave(match, duration=dt.timedelta(minutes=55))
    base.publish(world, match)
    plan_tournament(world.t, base.at(8, 2))
    plan_tournament(world.t, base.at(8, 13))
    assert set(change_mails().values_list("to_email", flat=True)) == {
        "mum@example.test",
        "ref@example.test",
    }
    assert all(
        any("moved" in line and "end" in line for line in d.payload["lines"])
        for d in change_mails()
    )


def test_legacy_seeding_queries_only_selected_matches(world):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    match = setup_recipient_states(world)
    other = world.match(2, home_team=world.mine, away_team=world.rival)
    base.publish(world, other)
    plan_tournament(world.t, base.at(8, 1))
    other_state = NotifiedItemState.objects.get(
        email="mum@example.test", item_key=f"soccer.match:{other.pk}:{world.mine.pk}"
    )
    other_state.notified_fp = other_state.current_fp
    other_state.save(update_fields=["notified_fp"])
    remove_legacy_end(world)
    base.resave(match, duration=dt.timedelta(minutes=55))
    with CaptureQueriesContext(connection) as queries:
        base.publish(world, match)
    selects = [
        query["sql"]
        for query in queries.captured_queries
        if query["sql"].lstrip().upper().startswith("SELECT")
        and '"core_notifieditemstate"' in query["sql"]
    ]
    assert len(selects) == 1
    assert f"soccer.match:{match.pk}:%" in selects[0]
    assert f"soccer.assign:{match.pk}:%" in selects[0]
    assert f"soccer.match:{other.pk}:%" not in selects[0]
    untouched = NotifiedItemState.objects.get(
        email="mum@example.test", item_key=f"soccer.match:{other.pk}:{world.mine.pk}"
    )
    assert "end" not in untouched.notified_fp
