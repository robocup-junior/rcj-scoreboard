"""Publication saves and notice choices for mixed calendar selections."""

import datetime as dt

import pytest
from django.utils import timezone

from core.fields.locations import room
from core.models import NotifiedItemState, OutboundEmail, ReminderRule, TeamEvent
from core.notifications.planner import plan_tournament
from core.team_events.service import TeamEventError
from soccer.tests import test_publish_changes as base
from tests.helpers import publish_items

pytestmark = pytest.mark.django_db
world = base.world


def test_invalid_event_rolls_back_match_and_welcome(host_client, world, monkeypatch):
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


@pytest.mark.parametrize("reason", ["urgent", "reminder"])
@pytest.mark.parametrize("notice", ["none", "now"])
def test_notice_choices_handle_immediately_due_changes(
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


def test_dont_notify_does_not_silence_unchanged_selected_match(
    host_client, world, host, monkeypatch
):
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


@pytest.mark.parametrize("selection", ["event", "mixed"])
def test_valid_selection_publishes_and_queues_welcome(host_client, world, selection):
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


@pytest.mark.parametrize("include_changed", [False, True])
def test_republish_does_not_silence_unchanged_match_pending_notice(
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


def test_republish_now_still_bundles_other_pending_changes(host_client, world, host, monkeypatch):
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
