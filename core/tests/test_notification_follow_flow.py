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


def test_stopping_one_follow_keeps_the_other_and_its_queued_reminder_unauthorized_or_kept(
    client, world
):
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
    assert second.active, "confirming again preserves another active follow's queue and baseline"

    # The second team's reminder stops that follow, and an unrelated follow does not authorize it.
    assert client.post(reminder.payload["manage_path"]).status_code == 200
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.active and not second.active
    OutboundEmail.objects.filter(kind="follow_confirm").delete()
    result = outbox.drain(at(13, 51))
    reminder.refresh_from_db()
    assert result.sent == 0 and result.dropped == 1 and reminder.status == "dropped"


@pytest.mark.sweep
def test_batched_follow_changes_offer_stops_for_the_teams_in_the_message(client, world):
    first = confirm(client, world, world.team)
    second_team = TeamFactory(league=world.league, name="Second club")
    second = confirm(client, world, second_team)
    first_match = fixture_match(world, world.team, 16)
    second_match = fixture_match(world, second_team, 17)
    plan_tournament(world.tournament, at(8))
    second_match.scheduled_start = at(18)
    second_match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, at(9))
    plan_tournament(world.tournament, at(9, 11))
    second_stop = reverse("core:notify_follow", args=[second.token])
    first_stop = reverse("core:notify_follow", args=[first.token])

    rendered = render_delivery(OutboundEmail.objects.get(kind="change"))

    assert second_stop in rendered.plain and second_stop in rendered.html
    assert first_stop not in rendered.plain and first_stop not in rendered.html
    assert second_stop in rendered.headers["List-Unsubscribe"]
    assert "Stop following Second club" in rendered.plain
    assert "No longer on your schedule" not in rendered.plain

    for match in (second_match, first_match):
        match.delete()
    plan_tournament(world.tournament, at(10))
    plan_tournament(world.tournament, at(10, 11))
    rendered = render_delivery(OutboundEmail.objects.filter(kind="change").order_by("pk").last())
    assert second_stop in rendered.plain and second_stop in rendered.html
    assert first_stop in rendered.plain and first_stop in rendered.html
    primary = rendered.headers["List-Unsubscribe"]
    assert second_stop in primary or first_stop in primary
    assert "No longer on your schedule" in rendered.plain


@pytest.mark.sweep
def test_reconfirmed_follow_starts_from_current_schedule_and_discards_old_queue(client, world):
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
    NotificationOptIn.objects.create(
        tournament=world.tournament, email="v@example.test", source="self"
    )  # an orphan opt-in changes nothing
    match.scheduled_start = at(16)
    match.save()
    assert follow(client, world).status_code == 302
    assert client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code == 200

    plan_tournament(world.tournament, at(13, 52))
    plan_tournament(world.tournament, at(14, 3))

    assert not OutboundEmail.objects.filter(pk=reminder.pk, status="queued").exists()
    assert not OutboundEmail.objects.filter(kind="change", status="queued").exists()
    assert OutboundEmail.objects.filter(pk=history.pk, status="sent").exists()


@pytest.mark.sweep
def test_a_queued_change_batch_keeps_only_its_current_team_scopes(client, world):
    """A follower and a contact each get a batch over two teams; removing the first team's
    follow or contact before sending leaves only the second team's lines."""
    second_team = TeamFactory(league=world.league)
    first_follow = confirm(client, world, world.team)
    confirm(client, world, second_team)
    first_contact = world.team.contacts.create(email="c@example.test", kind="mentor")
    second_team.contacts.create(email="c@example.test", kind="mentor")
    optins.record_optin(world.tournament, "c@example.test", source="self")
    first_match = fixture_match(world, world.team, 16)
    second_match = fixture_match(world, second_team, 17)
    plan_tournament(world.tournament, at(8))
    OutboundEmail.objects.filter(kind="follow_confirm").delete()

    def batch(first_hour, second_hour, now):
        for match, hour in ((first_match, first_hour), (second_match, second_hour)):
            match.scheduled_start = at(hour)
            match.save(update_fields=["scheduled_start"])
        plan_tournament(world.tournament, at(*now))
        plan_tournament(world.tournament, at(now[0], now[1] + 11))

    batch(18, 19, (9, 0))
    assert outbox.drain(at(9, 12)).sent == 2
    for message in mail.outbox:
        assert "16:00" in message.body and "17:00" in message.body, message.to
        assert "18:00" in message.body and "19:00" in message.body, message.to
    mail.outbox.clear()

    batch(20, 21, (10, 0))
    deliveries = OutboundEmail.objects.filter(kind="change", status="queued")
    assert deliveries.count() == 2
    assert client.post(reverse("core:notify_follow", args=[first_follow.token])).status_code == 200
    first_contact.delete()
    result = outbox.drain(at(10, 12))
    assert result.sent == 2
    for message in mail.outbox:
        assert "19:00" in message.body and "21:00" in message.body, message.to
        assert "18:00" not in message.body and "20:00" not in message.body, message.to
    for delivery in deliveries:
        delivery.refresh_from_db()
        assert delivery.status == "sent" and len(delivery.payload["lines"]) == 1
