"""Follow lifecycle regressions using the real public and planner paths."""

import pytest
from django.core import mail
from django.urls import reverse

from core.models import (
    NotificationOptIn,
    NotificationRecipientState,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.notifications.render import render_delivery
from core.tests.factories import TeamFactory
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, confirm, fixture_match, follow, two_follows
from core.tests.notification_follow_helpers import world as world

pytestmark = pytest.mark.django_db


def test_a_second_teams_reminder_stops_that_follow(client, world):
    first, second, reminder = two_follows(client, world)

    assert client.post(reminder.payload["manage_path"]).status_code == 200

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.active and not second.active


@pytest.mark.parametrize("both_teams", [False, True])
@pytest.mark.parametrize("removed", [False, True])
def test_batched_follow_changes_offer_stops_for_the_teams_in_the_message(
    client, world, both_teams, removed
):
    first = confirm(client, world, world.team)
    second_team = TeamFactory(league=world.league, name="Second club")
    second = confirm(client, world, second_team)
    first_match = fixture_match(world, world.team, 16)
    second_match = fixture_match(world, second_team, 17)
    plan_tournament(world.tournament, at(8))
    changed = [second_match, first_match] if both_teams else [second_match]
    for match in changed:
        if removed:
            match.delete()
        else:
            match.scheduled_start = at(18)
            match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, at(9))
    plan_tournament(world.tournament, at(9, 11))
    delivery = OutboundEmail.objects.get(kind="change")

    rendered = render_delivery(delivery)

    second_stop = reverse("core:notify_follow", args=[second.token])
    first_stop = reverse("core:notify_follow", args=[first.token])
    assert second_stop in rendered.plain and second_stop in rendered.html
    assert (first_stop in rendered.plain) is both_teams
    assert (first_stop in rendered.html) is both_teams
    primary = rendered.headers["List-Unsubscribe"]
    assert second_stop in primary or (both_teams and first_stop in primary)
    assert "Stop following Second club" in rendered.plain
    assert ("No longer on your schedule" in rendered.plain) is removed


@pytest.mark.parametrize("orphan_optin", [False, True])
def test_reconfirmed_follow_starts_from_current_schedule_and_discards_old_queue(
    client, world, orphan_optin
):
    subscription = confirm(client, world, world.team)
    match = fixture_match(world, world.team, 14)
    plan_tournament(world.tournament, at(8))
    plan_tournament(world.tournament, at(13, 50))
    reminder = OutboundEmail.objects.get(kind="reminder")
    history = OutboundEmail.objects.create(
        tournament=world.tournament,
        to_email="v@example.test",
        kind="change",
        status="sent",
        sent_at=at(8),
        subject="Earlier schedule notice",
    )
    assert client.post(reverse("core:notify_follow", args=[subscription.token])).status_code == 200
    if orphan_optin:
        NotificationOptIn.objects.create(
            tournament=world.tournament, email="v@example.test", source="self"
        )
    match.scheduled_start = at(16)
    match.save()
    assert follow(client, world).status_code == 302
    assert client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code == 200

    plan_tournament(world.tournament, at(13, 52))
    plan_tournament(world.tournament, at(14, 3))

    assert not OutboundEmail.objects.filter(pk=reminder.pk, status="queued").exists()
    assert not OutboundEmail.objects.filter(kind="change", status="queued").exists()
    assert OutboundEmail.objects.filter(pk=history.pk, status="sent").exists()


def test_confirming_again_preserves_another_active_follows_queue_and_baseline(client, world):
    first, second, reminder = two_follows(client, world)
    before = list(NotifiedItemState.objects.order_by("pk").values())
    marker = NotificationRecipientState.objects.get().pk
    assert client.post(reverse("core:notify_follow", args=[first.token])).status_code == 200
    assert follow(client, world).status_code == 302
    url = reverse("core:notify_confirm", args=[first.token])

    for _ in range(2):
        assert client.post(url).status_code == 200
        assert list(NotifiedItemState.objects.order_by("pk").values()) == before
        assert NotificationRecipientState.objects.get().pk == marker
        assert OutboundEmail.objects.filter(pk=reminder.pk, status="queued").exists()
    second.refresh_from_db()
    assert second.active


def test_an_unrelated_follow_does_not_authorize_a_stopped_teams_queued_reminder(client, world):
    first, second, reminder = two_follows(client, world)
    assert client.post(reverse("core:notify_follow", args=[second.token])).status_code == 200
    OutboundEmail.objects.filter(kind="follow_confirm").delete()

    result = outbox.drain(at(13, 51))

    reminder.refresh_from_db()
    first.refresh_from_db()
    assert first.active
    assert result.sent == 0 and result.dropped == 1 and reminder.status == "dropped"


@pytest.mark.parametrize("role", ["follow", "contact"])
@pytest.mark.parametrize("remove_first", [False, True])
def test_a_queued_change_batch_keeps_only_its_current_team_scopes(
    client, world, role, remove_first
):
    second_team = TeamFactory(league=world.league)
    if role == "follow":
        first_follow = confirm(client, world, world.team)
        confirm(client, world, second_team)
    else:
        first_contact = world.team.contacts.create(email="v@example.test", kind="mentor")
        second_team.contacts.create(email="v@example.test", kind="mentor")
        optins.record_optin(world.tournament, "v@example.test", source="self")
    first_match = fixture_match(world, world.team, 16)
    second_match = fixture_match(world, second_team, 17)
    plan_tournament(world.tournament, at(8))
    for match, hour in ((first_match, 18), (second_match, 19)):
        match.scheduled_start = at(hour)
        match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, at(9))
    plan_tournament(world.tournament, at(9, 11))
    delivery = OutboundEmail.objects.get(kind="change")
    if remove_first:
        if role == "follow":
            assert (
                client.post(reverse("core:notify_follow", args=[first_follow.token])).status_code
                == 200
            )
        else:
            first_contact.delete()
    OutboundEmail.objects.filter(kind="follow_confirm").delete()

    result = outbox.drain(at(9, 12))

    delivery.refresh_from_db()
    assert result.sent == 1 and delivery.status == "sent"
    body = mail.outbox[0].body
    assert "17:00" in body and "19:00" in body
    assert ("16:00" in body) is not remove_first
    assert ("18:00" in body) is not remove_first
    assert len(delivery.payload["lines"]) == (1 if remove_first else 2)
