"""Published length changes reach both teams and referees."""

import datetime as dt

import pytest
from django.utils import timezone

from core.fields.locations import room
from core.models import NotifiedItemState, OutboundEmail, ReminderRule, TeamEvent
from core.notifications.optin import record_optin
from core.notifications.planner import plan_tournament
from core.team_events.service import TeamEventError
from soccer.tests import publish_changes_helpers as base
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from tests.helpers import publish_items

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


def _duration_only_change_notifies_team_and_referee(world):
    match = setup_recipient_states(world)
    change_and_publish(world, match)
    addresses = set(change_mails().values_list("to_email", flat=True))
    assert addresses == {"mum@example.test", "ref@example.test"}
    for delivery in change_mails():
        assert any("end" in line.lower() for line in delivery.payload["lines"])


def _existing_states_are_seeded_silently_before_later_change(world):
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


def _first_duration_republish_preserves_legacy_baseline(world):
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


def _first_duration_republish_keeps_older_pending_move(world):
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
    # One notice carries both: the older pending move (Time row) and the new end (Ends row).
    assert all(
        any("Time: " in line and "Ends: " in line for line in d.payload["lines"])
        for d in change_mails()
    )


def _invalid_event_rolls_back_match_and_welcome(host_client, world, monkeypatch):
    match = world.match(1, home_team=world.mine, away_team=world.rival)
    event = TeamEvent.objects.create(
        tournament=world.t, name="Interview", starts_at=base.at(14), ends_at=base.at(15)
    )

    def refuse(*args, **kwargs):  # the event half fails after the match half has published
        raise TeamEventError(["Interview: refused."])

    monkeypatch.setattr("core.views.calendar_api.publish_events", refuse)
    response = publish_items(host_client, world.t, [("match", match.pk), ("event", event.pk)])
    assert response.status_code == 400
    match.refresh_from_db()
    event.refresh_from_db()
    assert not match.is_published and match.published_snapshot is None
    assert event.published_at is None
    assert not OutboundEmail.objects.filter(kind=OutboundEmail.Kind.WELCOME).exists()


def _notice_choices_handle_immediately_due_changes(
    host_client, world, host, monkeypatch, reason, notice
):
    now = base.at(12)
    monkeypatch.setattr(timezone, "now", lambda: now)
    host_client.force_login(host)
    monkeypatch.setattr(
        "core.notifications.planner.short_notice_minutes",
        lambda conf: 0 if reason == "reminder" else 30,
    )
    if reason == "urgent":
        for rule in ReminderRule.objects.filter(tournament=world.t):
            rule.reminders = []
            rule.save()
    match = world.match(1, home_team=world.mine, away_team=world.rival)
    base.publish(world, match)
    plan_tournament(world.t, now)
    base.resave(match, scheduled_start=now + dt.timedelta(minutes=15))
    response = publish_items(host_client, world.t, [("match", match.pk)], notice=notice)
    assert response.status_code == 200, response.content

    def delivered():
        return any(
            "change" in m.types for m in OutboundEmail.objects.filter(to_email="mum@example.test")
        )

    if notice == "now":
        assert delivered()
    else:
        plan_tournament(world.t, now + dt.timedelta(minutes=1))
        assert not delivered()


def _dont_notify_does_not_silence_unchanged_selected_match(host_client, world, host, monkeypatch):
    now = base.at(8)
    monkeypatch.setattr(timezone, "now", lambda: now)
    host_client.force_login(host)
    match = world.match(1, home_team=world.mine, away_team=world.rival)
    base.publish(world, match)
    plan_tournament(world.t, now)
    base.resave(match, scheduled_start=base.at(15))
    base.publish(world, match)
    plan_tournament(world.t, now)
    state = NotifiedItemState.objects.get(
        email="mum@example.test", item_key=f"soccer.match:{match.pk}:{world.mine.pk}"
    )
    assert state.pending_since is not None
    event = TeamEvent.objects.create(
        tournament=world.t,
        name="New event",
        starts_at=base.at(16),
        ends_at=base.at(17),
    )
    event.fields.add(room(world.t, "Room"))
    event.teams.add(world.mine)
    response = publish_items(
        host_client, world.t, [("match", match.pk), ("event", event.pk)], notice="none"
    )
    assert response.status_code == 200, response.content
    state.refresh_from_db()
    assert state.pending_since is not None
    plan_tournament(world.t, now + dt.timedelta(minutes=11))
    assert OutboundEmail.objects.filter(to_email="mum@example.test", kind="change").exists()


def _valid_selection_publishes_and_queues_welcome(host_client, world, selection):
    match = world.match(1, home_team=world.mine, away_team=world.rival)
    event = TeamEvent.objects.create(
        tournament=world.t,
        name="Interview",
        starts_at=base.at(14),
        ends_at=base.at(15),
    )
    event.fields.add(room(world.t, "Room"))
    items = [("event", event.pk)]
    if selection == "mixed":
        items.append(("match", match.pk))
    response = publish_items(host_client, world.t, items)
    assert response.status_code == 200, response.content
    match.refresh_from_db()
    event.refresh_from_db()
    assert match.is_published == (selection == "mixed")
    assert event.published_at is not None
    assert OutboundEmail.objects.filter(kind=OutboundEmail.Kind.WELCOME).count() == 1


def _republish_does_not_silence_unchanged_match_pending_notice(
    host_client, world, host, monkeypatch, include_changed
):
    now = base.at(8)
    monkeypatch.setattr(timezone, "now", lambda: now)
    host_client.force_login(host)
    match = world.match(1, home_team=world.mine, away_team=world.rival)
    changed_match = world.match(2, home_team=world.mine, away_team=world.third)
    base.publish(world, match, changed_match)
    plan_tournament(world.t, now)
    base.resave(match, scheduled_start=base.at(16))
    base.publish(world, match)
    plan_tournament(world.t, now)
    key = f"soccer.match:{match.pk}:{world.mine.pk}"
    state = NotifiedItemState.objects.get(email="mum@example.test", item_key=key)
    assert state.pending_since is not None
    items = [("match", match.pk)]
    if include_changed:
        base.resave(changed_match, scheduled_start=base.at(17))
        items.append(("match", changed_match.pk))
    response = publish_items(host_client, world.t, items, verb="republish", notice="none")
    assert response.status_code == 200, response.content
    state.refresh_from_db()
    assert state.pending_since is not None
    if include_changed:
        changed_state = NotifiedItemState.objects.get(
            email="mum@example.test", item_key=f"soccer.match:{changed_match.pk}:{world.mine.pk}"
        )
        assert changed_state.pending_since is None
        assert changed_state.notified_fp == changed_state.current_fp


def _republish_now_still_bundles_other_pending_changes(host_client, world, host, monkeypatch):
    now = base.at(8)
    monkeypatch.setattr(timezone, "now", lambda: now)
    host_client.force_login(host)
    first = world.match(1, home_team=world.mine, away_team=world.rival)
    second = world.match(2, home_team=world.mine, away_team=world.third)
    base.publish(world, first, second)
    plan_tournament(world.t, now)
    base.resave(first, scheduled_start=base.at(16))
    base.publish(world, first)
    plan_tournament(world.t, now)
    base.resave(second, scheduled_start=base.at(17))
    response = publish_items(
        host_client,
        world.t,
        [("match", first.pk), ("match", second.pk)],
        verb="republish",
        notice="now",
    )
    assert response.status_code == 200, response.content
    notice = OutboundEmail.objects.get(to_email="mum@example.test", kind="change")
    assert len(notice.payload["lines"]) == 2
    for match in (first, second):
        state = NotifiedItemState.objects.get(
            email="mum@example.test", item_key=f"soccer.match:{match.pk}:{world.mine.pk}"
        )
        assert state.pending_since is None


def test_duration_change_notices_part_1(world, host_client, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 1 of 2.)"""
    run_variants(
        [
            _first_duration_republish_keeps_older_pending_move,
            _invalid_event_rolls_back_match_and_welcome,
            (
                _notice_choices_handle_immediately_due_changes,
                {"reason": "urgent", "notice": "none"},
            ),
            (
                _notice_choices_handle_immediately_due_changes,
                {"reason": "reminder", "notice": "now"},
            ),
            _dont_notify_does_not_silence_unchanged_selected_match,
            (
                _republish_does_not_silence_unchanged_match_pending_notice,
                {"include_changed": False},
            ),
        ],
        world=world,
        host_client=host_client,
        monkeypatch=monkeypatch,
        host=host,
    )


@pytest.mark.sweep
def test_duration_change_notices_part_2(world, host_client, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 2 of 2.)"""
    run_variants(
        [
            _duration_only_change_notifies_team_and_referee,
            _existing_states_are_seeded_silently_before_later_change,
            _first_duration_republish_preserves_legacy_baseline,
            (_valid_selection_publishes_and_queues_welcome, {"selection": "event"}),
            (_valid_selection_publishes_and_queues_welcome, {"selection": "mixed"}),
            (_republish_does_not_silence_unchanged_match_pending_notice, {"include_changed": True}),
            _republish_now_still_bundles_other_pending_changes,
        ],
        world=world,
        host_client=host_client,
        monkeypatch=monkeypatch,
        host=host,
    )
