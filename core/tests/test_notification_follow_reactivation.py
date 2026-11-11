"""Follow lifecycle regressions using the real public and planner paths."""

import pytest
from django.urls import reverse

from core.models import (
    NotificationOptIn,
    NotificationRecipientState,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications.planner import plan_tournament
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, confirm, fixture_match, two_follows
from core.tests.notification_follow_helpers import world as world
from core.tests.test_notifications_follow import follow

pytestmark = pytest.mark.django_db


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
